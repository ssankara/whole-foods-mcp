---
name: grocery-order
description: Build and manage a Whole Foods grocery order using the Whole Foods MCP tools and saved usuals catalog. Use when the user wants to add groceries, build a shopping list, reorder staples, or manage their Whole Foods cart.
---

# Whole Foods Grocery Ordering

## Tools overview

| Tool | Purpose | When to use |
|------|---------|-------------|
| `check_session` | Verify login, CAPTCHA state, and store/ZIP | Before a run if session state is uncertain |
| `list_usuals` | Look up saved preferred ASINs | **Always check first** for staples / "the usual X" |
| `add_usual_to_cart` | Add a saved usual directly by alias | Deterministic reorder with zero search drift |
| `save_usual` | Save a preferred ASIN for next time | After the user picks a product they want to repeat |
| `remove_usual` | Delete a saved usual | When the user stops buying a staple |
| `search_whole_foods` | Find products by keyword | For items not in `usuals` — keep query to 1-2 words |
| `get_product_details` | Deep dive into a specific product | When checking ingredients, allergens, weight, or image |
| `add_to_cart` | Add a product by ASIN | After confirming the right product |
| `view_cart` | See what's currently in the cart | To verify adds, audit quantities, or show subtotal |
| `update_cart_quantity` | Set exact quantity (`0` removes) | When adjusting quantities of items already in cart |
| `remove_from_cart` | Remove a product by ASIN | When removing a specific item |
| `clear_cart` | Empty cart (`confirm=True` required) | Only after explicit user confirmation |
| `login` / `save_session` / `logout` | Manage Amazon browser session | First use, expired session, or CAPTCHA verification |

## Core workflow: Usuals → Search → Evaluate → Add → Verify

### Step 1: Check Usuals First
Call `list_usuals()` before searching. If the user asks for *"our usual oat milk"* or any recurring staple:
- Call `add_usual_to_cart(alias, quantity)` directly — no search drift.
- If `add_usual_to_cart` returns `ambiguous_usual`, show the candidates and ask.
- If it includes a `price_alert`, mention the price jump to the user.

### Step 2: Search (for non-usuals)
Call `search_whole_foods` with a simple 1-2 word query (`banana`, `eggs`, `oat milk`). Multi-word queries dilute Amazon Whole Foods search results.

### Step 3: Evaluate & Disambiguate
Never add blindly:
- Watch for bags vs. individual items (e.g. "1 onion" vs. "3lb bag").
- If options are ambiguous (organic vs. regular, sizes, brands), show the top 2-3 matches with price and size and ask the user to pick.
- Use `get_product_details` selectively for ingredients, allergens, or visual verification.

### Step 4: Add & Verify
- Call `add_to_cart(asin, quantity)` (works for weight-based produce and meat automatically; `can_add_to_cart=false` in search does NOT mean unavailable).
- HTTP 400 means genuinely unavailable at the selected store — search alternatives and ask before substituting.
- Finish every shopping run with `view_cart()` to verify every item, quantity, and subtotal.
- Offer to save newly chosen staples via `save_usual()`.

## Safety rules
- **Cart-only:** Never attempt checkout or payment.
- **Clear cart guard:** Always confirm with the user before passing `confirm=True` to `clear_cart`.
- **CAPTCHA / Auth errors:** Never retry in a loop — call `login()`, let the user complete sign-in/CAPTCHA in Chrome, then call `save_session()`.
