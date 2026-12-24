"""Shared fixtures for Whole Foods MCP tests.

Offline unit tests (test_usuals.py, test_server_unit.py) run anywhere with no
Amazon session. Live integration tests (test_search.py, test_add_to_cart.py,
test_cart_management.py, test_product_details.py) are automatically marked
``live`` and skipped unless a saved session exists in .browser_state/state.json.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import server

LIVE_TEST_FILES = {
    "test_add_to_cart.py",
    "test_cart_management.py",
    "test_product_details.py",
    "test_search.py",
}


def pytest_collection_modifyitems(items):
    """Mark live Amazon tests and skip them if no valid Amazon session exists."""
    skip_live = pytest.mark.skip(
        reason="No Amazon session found. Run `login` + `save_session` first."
    )
    for item in items:
        if Path(item.fspath).name in LIVE_TEST_FILES:
            item.add_marker(pytest.mark.live)
            if not server.STORAGE_FILE.exists():
                item.add_marker(skip_live)


@pytest.fixture(scope="session")
async def init_browser():
    """Initialize the browser once for live integration tests."""
    await server._ensure_context(headless=True)
    yield
    if server._browser:
        await server._browser.close()
    if server._playwright:
        await server._playwright.stop()


@pytest.fixture
async def clean_cart(init_browser):
    """Clear the cart before and after a live test that modifies it."""
    await server.clear_cart(confirm=True)
    yield
    await server.clear_cart(confirm=True)
