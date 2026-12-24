# Whole Foods MCP Server

An unofficial **cart-only** MCP server for Amazon Whole Foods Market, forked from [benjiebob/whole-foods-mcp](https://github.com/benjiebob/whole-foods-mcp) and extended with:

- **Local "Usuals" Catalog** (`~/.config/whole-foods-mcp/usuals.json`) — saves preferred Whole Foods ASINs so *"add our usual oat milk and eggs"* resolves deterministically with zero search drift and flags large price jumps.
- **Session & CAPTCHA Health Checks** (`check_session`, `logout`) — verifies login status, detects CAPTCHA checks cleanly, and shows your active Whole Foods delivery address/ZIP.
- **Safer Cart Management** — `update_cart_quantity` and a `confirm=True` safety guard on `clear_cart`. Checkout is **never** automated; you review and place the order yourself on Amazon.
- **Built-in MCP Prompts & Resource** — `wholefoods://usuals`, `add_grocery_list`, `recipe_to_cart`, and `weekly_restock`.
- **Apple Silicon (MacBook Air M1+) Ready** — native arm64 `uv` + Chrome/Playwright setup script that outputs absolute-path client config so macOS GUI apps always find `uv`.

---

## Quick Start on MacBook Air (M1 / Apple Silicon)

### 1. Run the macOS setup script

```bash
chmod +x scripts/setup_macos.sh
./scripts/setup_macos.sh
```

This installs `uv` (if missing), creates the `.venv` via `uv sync`, installs Playwright's native arm64 Chromium fallback, and prints the exact JSON snippet with your Mac's absolute `uv` path (typically `/opt/homebrew/bin/uv` or `~/.local/bin/uv`).

> **Why absolute paths matter on macOS:** GUI MCP clients (Claude Desktop, Cursor, Antigravity) don't always inherit your interactive zsh `PATH`. Using the full path printed by `scripts/setup_macos.sh` prevents `spawn uv ENOENT` errors.

### 2. Connect your local MCP client (`stdio`)

Paste the printed block into your MCP client config:

- **Claude Desktop:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Claude Code:** uses the included `.mcp.json` automatically when launched from this repo, or run `claude mcp add whole-foods -- /opt/homebrew/bin/uv --directory /ABS/PATH/TO/whole-foods-mcp run python server.py`
- **Cursor / Antigravity / other local MCP clients:** add the `whole-foods` server entry in your MCP settings JSON.

```json
{
  "mcpServers": {
    "whole-foods": {
      "command": "/opt/homebrew/bin/uv",
      "args": ["--directory", "/ABS/PATH/TO/whole-foods-mcp", "run", "python", "server.py"]
    }
  }
}
```

### 3. Authenticate Amazon once (zero passwords in MCP)

1. Tell your agent: **"Log in to Amazon Whole Foods"** (calls `login`).
2. A visible Chrome window opens to Amazon sign-in (using your installed macOS Google Chrome if available, so your password manager & passkeys work).
3. Sign in, finish 2FA, and verify your **Whole Foods delivery address** in the top-left of `amazon.com`.
4. Tell your agent: **"Save my Whole Foods session"** (calls `save_session`).

Cookies are saved locally in `.browser_state/state.json` (`0600` permissions, gitignored). Your usuals are stored separately in `~/.config/whole-foods-mcp/usuals.json` so clearing cookies never deletes your staples list.

---

## Using the "Usuals" Catalog

Instead of re-searching and risking brand/size drift every week, save your recurring staples once by ASIN:

- *"Search Whole Foods for organic oat milk, let me pick one, add it to cart, and save it as my usual oat milk."*
- *"Add our usual bananas, eggs, and oat milk to my Whole Foods cart."*
- *"Show my usuals list and tell me what's not already in my cart."*

How `add_usual_to_cart` behaves:
- **Exact alias / ASIN or single fuzzy match:** adds directly by ASIN (skipping search), increments `times_ordered`, refreshes `last_price`, and attaches a `price_alert` if the live price jumped ≥25% above your saved baseline.
- **Multiple fuzzy matches:** returns the candidates without adding so your agent asks you to pick instead of guessing.
- **No match:** tells your agent to search with a concise 1–2 word query and offer to save the pick afterward.

---

## Tools, Resources & Prompts

### Tools

| Category | Tool | Description |
| :--- | :--- | :--- |
| **Auth** | `check_session` | Verify login status, CAPTCHA state, active delivery location, and usuals count |
| **Auth** | `login` | Open visible Chrome/Chromium for manual Amazon sign-in & store selection |
| **Auth** | `save_session` | Save cookies (`0600`) and switch back to headless mode |
| **Auth** | `logout` | Clear saved browser session (preserves `usuals.json`) |
| **Search** | `search_whole_foods` | Read-only Whole Foods search (best with 1–2 word queries) |
| **Search** | `get_product_details` | Full details, ingredients, size, availability, and optional screenshot |
| **Cart** | `add_to_cart` | Add product by ASIN (`quantity` 1–50); handles weight-based produce/meat |
| **Cart** | `view_cart` | View current Whole Foods ALM cart items, quantities, and subtotal |
| **Cart** | `update_cart_quantity` | Set exact quantity for an ASIN (`0` removes it) |
| **Cart** | `remove_from_cart` | Remove an item by ASIN |
| **Cart** | `clear_cart` | Clear cart (requires `confirm=True`; `confirm=False` previews item count) |
| **Usuals** | `list_usuals` | Search/filter your saved preferred ASINs by query or category |
| **Usuals** | `save_usual` | Save or update a preferred product ASIN, default quantity, notes, and tags |
| **Usuals** | `remove_usual` | Remove a saved usual by alias or ASIN |
| **Usuals** | `add_usual_to_cart` | Resolve a usual and add its exact ASIN directly to cart |

### Resources
- `wholefoods://usuals` — Full JSON catalog of saved recurring Whole Foods items.

### Prompts
- `add_grocery_list(items)` — Usuals-first shopping workflow with disambiguation and final `view_cart` check.
- `recipe_to_cart(recipe, servings=4)` — Break a recipe into ingredients, skip pantry items you have, and cart the rest.
- `weekly_restock()` — Compare your saved usuals against your current cart.

---

## Environment Variables (Optional)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WF_STATE_DIR` | `./.browser_state` | Directory for Playwright `state.json` session cookies |
| `WF_USUALS_FILE` | `~/.config/whole-foods-mcp/usuals.json` | Path to your saved usuals JSON file |

---

## Testing

```bash
# Run offline unit tests (usuals store, tool guards, session/CAPTCHA detection, prompts)
uv run pytest -m "not live"

# Run live Amazon integration tests (requires an authenticated .browser_state/state.json)
uv run pytest -m live
```

## Notes & Disclaimer

- **Personal, cart-only use:** Checkout and payment are intentionally excluded.
- **Unofficial tool:** Not affiliated with Amazon or Whole Foods Market. Amazon may change its DOM/ALM endpoints at any time.
- **Upstream credit:** Forked from [benjiebob/whole-foods-mcp](https://github.com/benjiebob/whole-foods-mcp) (MIT License).
