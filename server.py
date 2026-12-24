"""
MCP Server for Amazon Whole Foods grocery ordering.

Uses Playwright to maintain an authenticated browser session and exposes
cart-only tools for searching products, managing a local "usuals" staples
catalog, adding items to the Whole Foods ALM cart, and reviewing/editing
cart contents. Checkout and payment remain strictly manual.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from usuals import UsualsStore, normalize_asin

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_DEFAULT_STATE_DIR = Path(__file__).parent / ".browser_state"


def _resolve_storage_dir() -> Path:
    override = os.environ.get("WF_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _DEFAULT_STATE_DIR


STORAGE_DIR = _resolve_storage_dir()
STORAGE_FILE = STORAGE_DIR / "state.json"

WF_BRAND_ID = "VUZHIFdob2xlIEZvb2Rz"
WF_CART_URL = f"https://www.amazon.com/cart/localmarket?almBrandId={WF_BRAND_ID}"
WF_HOME = "https://www.amazon.com/?i=wholefoods"
SIGNIN_URL = (
    "https://www.amazon.com/ap/signin?"
    "openid.pape.max_auth_age=0"
    "&openid.return_to=https%3A%2F%2Fwww.amazon.com%2F%3Fi%3Dwholefoods"
    "&openid.identity=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
    "&openid.assoc_handle=usflex"
    "&openid.mode=checkid_setup"
    "&openid.claimed_id=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
    "&openid.ns=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0"
)

MAX_CONCURRENT_PAGES = 4
MAX_QUANTITY = 50
PRICE_JUMP_WARN_RATIO = 0.25

usuals_store = UsualsStore()

# ---------------------------------------------------------------------------
# Browser management
# ---------------------------------------------------------------------------

_playwright = None
_browser: Browser | None = None
_context: BrowserContext | None = None
_main_page: Page | None = None
_browser_lock: asyncio.Lock | None = None
_page_semaphore: asyncio.Semaphore | None = None


def _get_browser_lock() -> asyncio.Lock:
    global _browser_lock
    if _browser_lock is None:
        _browser_lock = asyncio.Lock()
    return _browser_lock


def _get_page_semaphore() -> asyncio.Semaphore:
    global _page_semaphore
    if _page_semaphore is None:
        _page_semaphore = asyncio.Semaphore(MAX_CONCURRENT_PAGES)
    return _page_semaphore


async def _launch_browser(headless: bool = True) -> Browser:
    """Launch installed Chrome (recommended on macOS) or fall back to Playwright Chromium."""
    try:
        return await _playwright.chromium.launch(headless=headless, channel="chrome")
    except Exception:
        return await _playwright.chromium.launch(headless=headless)


async def _ensure_context(headless: bool = True) -> BrowserContext:
    """Launch browser and restore session if needed. Returns the shared context."""
    global _playwright, _browser, _context

    async with _get_browser_lock():
        if _context:
            return _context

        if _playwright is None:
            _playwright = await async_playwright().start()

        if STORAGE_FILE.exists():
            _browser = await _launch_browser(headless=headless)
            _context = await _browser.new_context(storage_state=str(STORAGE_FILE))
        else:
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            _browser = await _launch_browser(headless=headless)
            _context = await _browser.new_context()

        return _context


async def _get_main_page() -> Page:
    """Get or create the main page for navigation-based tools (login, cart)."""
    global _main_page
    ctx = await _ensure_context()
    if _main_page and not _main_page.is_closed():
        return _main_page
    _main_page = await ctx.new_page()
    return _main_page


async def _inspect_page_state(page: Page) -> dict[str, Any]:
    """Inspect an Amazon page for auth state, CAPTCHA challenges, and selected store/ZIP."""
    url = getattr(page, "url", "") or ""
    lower_url = url.lower()

    if "validatecaptcha" in lower_url:
        return {
            "logged_in": False,
            "captcha_detected": True,
            "delivery_location": "",
            "url": url,
        }
    if "/ap/signin" in lower_url:
        return {
            "logged_in": False,
            "captcha_detected": False,
            "delivery_location": "",
            "url": url,
        }

    try:
        dom_info = await page.evaluate(
            """() => {
                const captchaEl = document.querySelector('form[action*="validateCaptcha"], #captchacharacters');
                const acctEl = document.querySelector('#nav-link-accountList-nav-line-1');
                const locEl = document.querySelector('#glow-ingress-line2, #nav-global-location-popover-link');
                return {
                    captcha: !!captchaEl,
                    accountText: acctEl ? acctEl.textContent.trim() : null,
                    locationText: locEl ? locEl.textContent.replace(/\\s+/g, ' ').trim() : ''
                };
            }"""
        )
    except Exception:
        return {
            "logged_in": True,
            "captcha_detected": False,
            "delivery_location": "",
            "url": url,
        }

    if dom_info.get("captcha"):
        return {
            "logged_in": False,
            "captcha_detected": True,
            "delivery_location": dom_info.get("locationText", ""),
            "url": url,
        }

    acct_text = dom_info.get("accountText")
    if acct_text is None:
        logged_in = True
    else:
        logged_in = "sign in" not in acct_text.lower()

    return {
        "logged_in": logged_in,
        "captcha_detected": False,
        "delivery_location": dom_info.get("locationText", ""),
        "url": url,
    }


async def _is_logged_in(page: Page) -> bool:
    """Return True if the current page shows an authenticated Amazon session."""
    state = await _inspect_page_state(page)
    return bool(state["logged_in"]) and not bool(state["captcha_detected"])


async def _assert_session_ready(page: Page) -> dict[str, Any]:
    """Raise a descriptive RuntimeError if the page hit CAPTCHA or is signed out."""
    state = await _inspect_page_state(page)
    if state["captcha_detected"]:
        raise RuntimeError(
            "Amazon displayed a CAPTCHA or verification check. "
            "Call login() to complete verification manually in Chrome, then call save_session()."
        )
    if not state["logged_in"]:
        raise RuntimeError(
            "Session expired or not logged in. Call login() then save_session() before retrying."
        )
    return state


async def _new_wf_page() -> Page:
    """Create a fresh page on a Whole Foods URL. Caller must close it when done."""
    ctx = await _ensure_context()
    page = await ctx.new_page()
    await page.goto(WF_HOME, wait_until="domcontentloaded")
    await asyncio.sleep(random.uniform(0.6, 1.1))
    try:
        await _assert_session_ready(page)
    except Exception:
        await page.close()
        raise
    return page


async def _save_state() -> None:
    """Persist browser cookies/storage for future sessions with owner-only permissions."""
    async with _get_browser_lock():
        if _context:
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            await _context.storage_state(path=str(STORAGE_FILE))
            try:
                os.chmod(STORAGE_FILE, 0o600)
            except OSError:
                pass


def _parse_price_float(price_str: str) -> float | None:
    """Parse a currency string like '$4.99' into a float, or None."""
    if not price_str:
        return None
    match = re.search(r"(\d+(?:\.\d{1,2})?)", price_str.replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _validate_quantity(quantity: int, *, allow_zero: bool = False) -> int:
    min_val = 0 if allow_zero else 1
    if not isinstance(quantity, int) or quantity < min_val or quantity > MAX_QUANTITY:
        raise ValueError(f"quantity must be an integer between {min_val} and {MAX_QUANTITY}.")
    return quantity


# ---------------------------------------------------------------------------
# JS helpers — loaded from js/ directory
# ---------------------------------------------------------------------------

JS_DIR = Path(__file__).parent / "js"


def _load_js(filename: str) -> str:
    return (JS_DIR / filename).read_text(encoding="utf-8")


SEARCH_JS = _load_js("search.js")
PRODUCT_DETAILS_JS = _load_js("product_details.js")
ADD_TO_CART_JS = _load_js("add_to_cart.js")

# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

mcp = FastMCP("whole-foods")


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@mcp.resource("wholefoods://usuals")
def resource_usuals() -> str:
    """Read the full local catalog of saved Whole Foods usuals (preferred ASINs)."""
    return json.dumps(
        {
            "usuals_file": str(usuals_store.path),
            "count": len(usuals_store.all_items()),
            "items": usuals_store.all_items(),
        },
        indent=2,
    )


# ---------------------------------------------------------------------------
# Authentication & session tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def check_session() -> str:
    """Verify Amazon login status, CAPTCHA state, and selected Whole Foods delivery address.

    Call this before a shopping run if you aren't sure whether the saved session
    is still active or bound to the user's Whole Foods store/ZIP.
    """
    state_exists = STORAGE_FILE.exists()
    usuals_count = len(usuals_store.all_items())

    if not state_exists and _context is None:
        return json.dumps(
            {
                "logged_in": False,
                "captcha_detected": False,
                "delivery_location": "",
                "state_file_exists": False,
                "storage_file": str(STORAGE_FILE),
                "usuals_count": usuals_count,
                "message": "No saved Amazon session found. Call login(), sign in via Chrome, then call save_session().",
            },
            indent=2,
        )

    async with _get_page_semaphore():
        ctx = await _ensure_context(headless=True)
        page = await ctx.new_page()
        try:
            await page.goto(WF_HOME, wait_until="domcontentloaded")
            await asyncio.sleep(1.0)
            state = await _inspect_page_state(page)
        finally:
            await page.close()

    if state["captcha_detected"]:
        msg = "Amazon CAPTCHA/verification check detected. Call login() to complete it in Chrome, then save_session()."
    elif not state["logged_in"]:
        msg = "Amazon session is logged out or expired. Call login() then save_session()."
    else:
        loc = state["delivery_location"] or "unknown address (verify in top-left of amazon.com)"
        msg = f"Logged in and ready. Delivery location: {loc}."

    return json.dumps(
        {
            "logged_in": state["logged_in"],
            "captcha_detected": state["captcha_detected"],
            "delivery_location": state["delivery_location"],
            "state_file_exists": state_exists,
            "storage_file": str(STORAGE_FILE),
            "usuals_count": usuals_count,
            "message": msg,
        },
        indent=2,
    )


@mcp.tool()
async def login() -> str:
    """Open a visible browser window for the user to log into Amazon.

    Call this first if the session has expired, on first use, or if Amazon
    requests CAPTCHA/2FA verification. The user signs in directly in Chrome
    (password managers and passkeys work normally), verifies their Whole Foods
    delivery address in the top-left of amazon.com, and then calls save_session.
    """
    global _browser, _context, _main_page

    async with _get_browser_lock():
        if _context:
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            await _context.storage_state(path=str(STORAGE_FILE))
            await _browser.close()
            _context = None
            _browser = None
            _main_page = None

    await _ensure_context(headless=False)
    page = await _get_main_page()
    await page.goto(SIGNIN_URL, wait_until="domcontentloaded")
    return (
        "Browser opened to Amazon login page. Please sign in manually, complete any 2FA, "
        "confirm your Whole Foods delivery address (top-left of amazon.com), then call save_session()."
    )


@mcp.tool()
async def save_session() -> str:
    """Save the current browser session and switch back to headless mode.

    Call this after logging in. Persists cookies/storage to disk (0600 permissions),
    then restarts the browser in headless mode for all subsequent operations.
    """
    global _browser, _context, _main_page

    await _save_state()

    async with _get_browser_lock():
        if _browser:
            await _browser.close()
            _context = None
            _browser = None
            _main_page = None

    await _ensure_context(headless=True)
    return f"Session saved to {STORAGE_FILE}. Browser switched to headless mode."


@mcp.tool()
async def logout() -> str:
    """Clear the saved Amazon browser session without touching your usuals catalog."""
    global _browser, _context, _main_page

    async with _get_browser_lock():
        if _browser:
            await _browser.close()
            _context = None
            _browser = None
            _main_page = None

        removed = False
        if STORAGE_FILE.exists():
            STORAGE_FILE.unlink()
            removed = True

    return json.dumps(
        {
            "logged_out": True,
            "removed_state_file": removed,
            "usuals_preserved": True,
        }
    )


# ---------------------------------------------------------------------------
# Product discovery tools (read-only)
# ---------------------------------------------------------------------------


@mcp.tool()
async def search_whole_foods(query: str) -> str:
    """Search for a product on Whole Foods.

    IMPORTANT SEARCH TIPS:
    - Check list_usuals() FIRST when the user asks for recurring staples or "the usual X".
    - Use simple, short queries (1-2 words) for best results, especially for produce.
      Good: "banana", "nectarine", "apple"
      Bad: "organic fuji apple fresh produce", "fresh peach nectarine plum stone fruit"
    - Multi-word queries dilute results and often return irrelevant items.
    - When an item isn't found, try related items as SEPARATE searches
      (e.g. peach not available -> try "nectarine", then "plum" separately).
    - can_add_to_cart=false does NOT mean unavailable. Weight-based items (produce,
      meat, deli) show false in search but CAN be added via the product page fallback
      in add_to_cart. Only HTTP 400 from add_to_cart means truly unavailable.
    - Bags vs individual: pay attention to whether results are bags (e.g. "48 Ounce Bag")
      or individual items. Match to what the user actually wants.

    Args:
        query: Search terms — keep short and simple for best results.

    Returns:
        JSON array of up to 10 results with asin, title, price, size, and url.
    """
    clean_query = query.strip()
    if not clean_query:
        return json.dumps({"error": "Search query cannot be empty."})

    async with _get_page_semaphore():
        page = await _new_wf_page()
        try:
            results = await page.evaluate(SEARCH_JS, clean_query)
        finally:
            await page.close()

    summary = []
    for i, r in enumerate(results[:10]):
        asin = r["asin"]
        entry = {
            "index": i,
            "asin": asin,
            "title": r["title"],
            "price": r.get("price", ""),
            "description": r.get("description", ""),
            "size": r.get("size", ""),
            "can_add_to_cart": r["canAddToCart"],
            "url": f"https://www.amazon.com/dp/{asin}?almBrandId={WF_BRAND_ID}&fpw=alm&s=wholefoods",
        }
        summary.append(entry)

    return json.dumps(summary, indent=2)


@mcp.tool()
async def get_product_details(asin: str, include_screenshot: bool = True) -> str:
    """Fetch detailed product information from a Whole Foods product page.

    Returns title, description, feature bullets, size, price, image URL, and
    optionally a screenshot of the product page. Use selectively when you need
    ingredients, allergens, exact size/weight, or to disambiguate similar items.

    Args:
        asin: The Amazon ASIN of the product (from search_whole_foods or list_usuals).
        include_screenshot: Save a PNG screenshot path for visual inspection (default True).
    """
    norm_asin = normalize_asin(asin)
    async with _get_page_semaphore():
        page = await _new_wf_page()
        try:
            url = f"https://www.amazon.com/dp/{norm_asin}?almBrandId={WF_BRAND_ID}&fpw=alm&s=wholefoods"
            await page.goto(url, wait_until="domcontentloaded")
            await asyncio.sleep(1.5)
            await _assert_session_ready(page)

            details = await page.evaluate(PRODUCT_DETAILS_JS, norm_asin)

            if include_screenshot:
                path = Path(tempfile.mktemp(suffix=".png", prefix=f"wf_product_{norm_asin}_"))
                await page.screenshot(path=str(path), full_page=False)
                details["screenshot"] = str(path)
        finally:
            await page.close()

    details["url"] = url
    return json.dumps(details, indent=2)


# ---------------------------------------------------------------------------
# Cart management tools (strictly cart-only — no checkout)
# ---------------------------------------------------------------------------


@mcp.tool()
async def add_to_cart(asin: str, quantity: int = 1) -> str:
    """Add a specific product to the Whole Foods cart by its ASIN.

    Use list_usuals() or search_whole_foods() first to get the right ASIN,
    then call this tool to add it. Fetches the product page directly for a
    fresh add-to-cart token, so it works for weight-based produce and meat.

    IMPORTANT NOTES:
    - HTTP 400 means the item is genuinely unavailable at the selected store.
    - Checkout is never automated; the user reviews and checks out manually.

    Args:
        asin: The Amazon ASIN of the product to add.
        quantity: How many units to add (1 to 50, default 1).

    Returns:
        Confirmation JSON of what was added, or an error message.
    """
    norm_asin = normalize_asin(asin)
    qty = _validate_quantity(quantity, allow_zero=False)

    async with _get_page_semaphore():
        page = await _new_wf_page()
        try:
            result = await page.evaluate(
                ADD_TO_CART_JS, {"asin": norm_asin, "quantity": qty}
            )
        finally:
            await page.close()

    if result.get("success"):
        await _save_state()
        return json.dumps(
            {
                "added": result.get("title", norm_asin),
                "asin": result["asin"],
                "price": result.get("price", ""),
                "quantity": result.get("quantity", qty),
            }
        )

    error_code = "auth_or_captcha_required" if result.get("auth_or_captcha") else "could_not_add"
    return json.dumps(
        {
            "error": error_code,
            "asin": norm_asin,
            "reason": result.get("reason", "Unknown error"),
        }
    )


@mcp.tool()
async def view_cart() -> str:
    """Navigate to the Whole Foods cart and return a summary of items and subtotal."""
    page = await _get_main_page()
    await page.goto(WF_CART_URL, wait_until="domcontentloaded")
    await asyncio.sleep(2)
    await _assert_session_ready(page)

    cart_info = await page.evaluate(_load_js("view_cart.js"))
    return json.dumps(cart_info, indent=2)


@mcp.tool()
async def remove_from_cart(asin: str) -> str:
    """Remove an item completely from the Whole Foods cart by its ASIN.

    Args:
        asin: The Amazon ASIN of the product to remove. Use view_cart to find ASINs.
    """
    norm_asin = normalize_asin(asin)
    page = await _get_main_page()

    await page.goto(WF_CART_URL, wait_until="domcontentloaded")
    await asyncio.sleep(2)
    await _assert_session_ready(page)

    delete_selector = f'[data-asin="{norm_asin}"] input[value="Delete"]'
    delete_btn = await page.query_selector(delete_selector)

    if not delete_btn:
        delete_selector = f'[data-asin="{norm_asin}"] .sc-action-delete input'
        delete_btn = await page.query_selector(delete_selector)

    if not delete_btn:
        return json.dumps({"error": "Item not found in cart or no delete button", "asin": norm_asin})

    await delete_btn.click()

    await asyncio.sleep(2)
    await page.wait_for_load_state("domcontentloaded")
    await asyncio.sleep(1)

    still_there = await page.query_selector(f'[data-asin="{norm_asin}"]')
    if still_there:
        return json.dumps({"error": "Delete clicked but item still in cart", "asin": norm_asin})

    await _save_state()
    return json.dumps({"removed": True, "asin": norm_asin})


@mcp.tool()
async def update_cart_quantity(asin: str, quantity: int) -> str:
    """Set the exact quantity of an item in the Whole Foods cart.

    Setting quantity=0 removes the item. For quantity >= 1, removes any existing
    line item for that ASIN and re-adds it at the requested quantity for
    consistent behavior across packaged and weight-based items.

    Args:
        asin: The Amazon ASIN of the product.
        quantity: Target quantity (0 to remove, or 1 to 50).
    """
    norm_asin = normalize_asin(asin)
    qty = _validate_quantity(quantity, allow_zero=True)

    if qty == 0:
        return await remove_from_cart(norm_asin)

    # Remove existing entry if present (ignore "not found" so setting qty on a new item still works)
    remove_res = json.loads(await remove_from_cart(norm_asin))
    if remove_res.get("error") and "Delete clicked but item still in cart" in remove_res["error"]:
        return json.dumps(
            {
                "updated": False,
                "asin": norm_asin,
                "error": remove_res["error"],
            }
        )

    add_res = json.loads(await add_to_cart(norm_asin, quantity=qty))
    if "added" in add_res:
        return json.dumps(
            {
                "updated": True,
                "asin": norm_asin,
                "title": add_res["added"],
                "quantity": add_res["quantity"],
                "price": add_res.get("price", ""),
            }
        )

    return json.dumps(
        {
            "updated": False,
            "asin": norm_asin,
            "error": add_res.get("error", "could_not_update"),
            "reason": add_res.get("reason", "Failed to re-add item at new quantity"),
        }
    )


@mcp.tool()
async def clear_cart(confirm: bool = False) -> str:
    """Remove all items from the Whole Foods cart.

    Safety guard: requires confirm=True. Calling with confirm=False (default)
    only previews how many items are currently in the cart without deleting them.

    Args:
        confirm: Must be True to actually clear the cart.
    """
    page = await _get_main_page()
    await page.goto(WF_CART_URL, wait_until="domcontentloaded")
    await asyncio.sleep(2)
    await _assert_session_ready(page)

    item_count = await page.evaluate("() => document.querySelectorAll('[data-asin]').length")
    if item_count == 0:
        return json.dumps({"cleared": True, "message": "Cart is already empty"})

    if not confirm:
        return json.dumps(
            {
                "cleared": False,
                "requires_confirmation": True,
                "item_count": item_count,
                "message": (
                    f"Cart currently has {item_count} item(s). Ask the user to confirm, "
                    "then call clear_cart(confirm=True) to empty it."
                ),
            }
        )

    await page.evaluate(_load_js("clear_cart_click.js"))
    await asyncio.sleep(1)

    click_result = await page.evaluate(_load_js("clear_cart_find_button.js"))
    if not click_result.get("clicked"):
        return json.dumps({"cleared": False, "reason": "Could not find clear cart button"})

    await asyncio.sleep(2)
    confirm_result = await page.evaluate(_load_js("clear_cart_confirm.js"))

    await asyncio.sleep(2)
    await _save_state()

    if confirm_result.get("confirmed"):
        return json.dumps({"cleared": True, "message": f"Cleared cart (had {item_count} items)"})
    return json.dumps(
        {"cleared": False, "message": "Clicked 'Clear cart' but could not confirm dialog"}
    )


# ---------------------------------------------------------------------------
# "Usuals" (preferred staples) tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def list_usuals(query: str = "", category: str = "") -> str:
    """List or search your saved Whole Foods "usuals" (preferred ASINs).

    Call this BEFORE search_whole_foods() whenever the user asks for recurring
    staples (e.g. "our usual oat milk", "bananas", "eggs") so you add the exact
    preferred product deterministically with zero search drift.

    Args:
        query: Optional search term matching alias, title, tags, notes, or ASIN.
        category: Optional category filter (e.g. "produce", "dairy", "bakery", "pantry", "meat").
    """
    matches = usuals_store.search(query=query, category=category)
    return json.dumps(
        {
            "count": len(matches),
            "usuals_file": str(usuals_store.path),
            "items": matches,
        },
        indent=2,
    )


@mcp.tool()
async def save_usual(
    alias: str,
    asin: str,
    title: str,
    category: str = "other",
    default_quantity: int = 1,
    last_price: str = "",
    size: str = "",
    notes: str = "",
    tags: list[str] | None = None,
) -> str:
    """Save or update a preferred Whole Foods item in the local usuals catalog.

    Use this after the user picks a product they want to reorder regularly
    (for example: alias="oat milk", asin="B07...", title="Oatly Original Oatmilk, 64 fl oz").

    Args:
        alias: Short memorable name (e.g. "oat milk", "bananas", "sourdough bread").
        asin: Exact Amazon ASIN for this Whole Foods product.
        title: Product title for human readability.
        category: Grouping such as "produce", "dairy", "meat", "bakery", "pantry", "beverages", "frozen", "other".
        default_quantity: Default quantity when reordering via add_usual_to_cart (default 1).
        last_price: Baseline price string (e.g. "$4.99") used to notice price jumps.
        size: Pack size/weight string (e.g. "64 fl oz", "12 ct").
        notes: Optional user preference notes (e.g. "organic only, unsweetened").
        tags: Optional list of synonym tags (e.g. ["milk", "oatly"]).
    """
    entry = usuals_store.save(
        alias=alias,
        asin=asin,
        title=title,
        category=category,
        default_quantity=default_quantity,
        last_price=last_price,
        size=size,
        notes=notes,
        tags=tags,
    )
    return json.dumps({"saved": True, "item": entry}, indent=2)


@mcp.tool()
async def remove_usual(alias_or_asin: str) -> str:
    """Remove an item from the local usuals catalog by its alias or ASIN.

    Args:
        alias_or_asin: Saved alias (e.g. "oat milk") or ASIN to delete.
    """
    removed = usuals_store.remove(alias_or_asin)
    if removed is None:
        return json.dumps({"removed": False, "error": "Usual not found", "query": alias_or_asin})
    return json.dumps({"removed": True, "item": removed}, indent=2)


@mcp.tool()
async def add_usual_to_cart(alias_or_query: str, quantity: int | None = None) -> str:
    """Resolve a saved usual by alias/query and add its exact ASIN directly to the cart.

    Skips product search for deterministic, drift-free reordering. If multiple
    saved usuals match ambiguously, returns the candidates without adding so
    the agent can ask the user to pick.

    Args:
        alias_or_query: Saved alias, tag, ASIN, or search phrase (e.g. "oat milk").
        quantity: Optional override quantity; defaults to the item's saved default_quantity.
    """
    matched, candidates = usuals_store.resolve(alias_or_query)

    if matched is None:
        if candidates:
            return json.dumps(
                {
                    "error": "ambiguous_usual",
                    "query": alias_or_query,
                    "message": "Multiple saved usuals matched. Ask the user which one to add.",
                    "candidates": candidates,
                },
                indent=2,
            )
        return json.dumps(
            {
                "error": "usual_not_found",
                "query": alias_or_query,
                "message": (
                    "No matching usual saved. Call search_whole_foods() with a short 1-2 word "
                    "query, add_to_cart(), and offer to save_usual() for next time."
                ),
            },
            indent=2,
        )

    qty = _validate_quantity(
        quantity if quantity is not None else int(matched.get("default_quantity", 1)),
        allow_zero=False,
    )
    previous_price = matched.get("last_price", "")

    add_result = json.loads(await add_to_cart(matched["asin"], quantity=qty))
    if "added" not in add_result:
        return json.dumps(
            {
                "error": add_result.get("error", "could_not_add"),
                "usual": matched,
                "reason": add_result.get("reason", "Unknown error"),
                "hint": "If out of stock (HTTP 400), search for an alternative and ask the user before substituting.",
            },
            indent=2,
        )

    live_price = add_result.get("price", "")
    updated_usual = usuals_store.record_order(matched["alias"], live_price=live_price)

    response: dict[str, Any] = {
        "added": add_result["added"],
        "alias": matched["alias"],
        "asin": matched["asin"],
        "quantity": add_result["quantity"],
        "price": live_price or previous_price,
        "times_ordered": updated_usual.get("times_ordered", 1) if updated_usual else 1,
    }

    old_val = _parse_price_float(previous_price)
    new_val = _parse_price_float(live_price)
    if old_val and new_val and old_val > 0:
        pct_change = (new_val - old_val) / old_val
        if pct_change >= PRICE_JUMP_WARN_RATIO:
            response["price_alert"] = (
                f"Price increased {round(pct_change * 100)}% vs saved baseline "
                f"({previous_price} -> {live_price})."
            )

    return json.dumps(response, indent=2)


# ---------------------------------------------------------------------------
# MCP Prompts (reusable agent workflows)
# ---------------------------------------------------------------------------


@mcp.prompt()
def add_grocery_list(items: str) -> str:
    """Turn a plain-English grocery list into a verified Whole Foods cart."""
    return (
        f"Help me add these groceries to my Whole Foods cart:\n{items}\n\n"
        "Follow this workflow:\n"
        "1. First call `list_usuals()` to check which items already have a saved preferred ASIN.\n"
        "2. For items in my usuals, call `add_usual_to_cart(alias, quantity)` directly.\n"
        "3. For items NOT in my usuals, call `search_whole_foods()` using short 1-2 word queries "
        "(e.g. 'banana', 'oat milk'). Never guess when options are ambiguous (e.g. organic vs regular, "
        "bag vs individual, brand/size variants) — show me the top 2-3 matches with size & price and ask.\n"
        "4. If an item is unavailable (HTTP 400), suggest close alternatives and ask before substituting.\n"
        "5. Finish by calling `view_cart()` to verify every item, quantity, and subtotal.\n"
        "6. Offer to save any newly chosen staple with `save_usual()` so future orders are deterministic.\n"
        "Never attempt checkout — I will review and check out on Amazon myself."
    )


@mcp.prompt()
def recipe_to_cart(recipe: str, servings: int = 4) -> str:
    """Break a meal or recipe into Whole Foods ingredients and add what is needed."""
    return (
        f"Plan a Whole Foods grocery order for: {recipe} (for {servings} servings).\n\n"
        "1. List the ingredients needed and separate pantry basics (salt, olive oil, etc.) from items to buy.\n"
        "2. Ask me quickly which pantry items I already have before adding everything.\n"
        "3. Check `list_usuals()` first for matching staples, then search remaining items with short 1-2 word queries.\n"
        "4. Add confirmed items to my Whole Foods cart and finish with `view_cart()` showing the subtotal."
    )


@mcp.prompt()
def weekly_restock() -> str:
    """Review saved Whole Foods usuals grouped by category and build this week's cart."""
    return (
        "Call `list_usuals()` and `view_cart()`.\n"
        "Show my saved usuals grouped by category (with default quantity and last known price), "
        "noting anything already in my cart, and ask which ones I want to add for this week's order."
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
