"""Offline unit tests for server.py MCP tools, resources, prompts, and safety guards."""

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import server
from usuals import UsualsStore


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    store = UsualsStore(tmp_path / "usuals.json")
    monkeypatch.setattr(server, "usuals_store", store)
    return store


class FakePage:
    """Minimal Playwright Page double for offline unit testing."""

    def __init__(self, url="https://www.amazon.com/?i=wholefoods", eval_results=None):
        self.url = url
        self._eval_results = list(eval_results or [])
        self.closed = False

    async def goto(self, url, wait_until="domcontentloaded"):
        self.url = url

    async def evaluate(self, script, arg=None):
        if self._eval_results:
            val = self._eval_results.pop(0)
            return val(arg) if callable(val) else val
        return {}

    async def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed


class TestMcpSurfaceRegistration:
    async def test_expected_tools_registered(self):
        tools = await server.mcp.list_tools()
        names = {t.name for t in tools}
        expected = {
            "check_session",
            "login",
            "save_session",
            "logout",
            "search_whole_foods",
            "get_product_details",
            "add_to_cart",
            "view_cart",
            "remove_from_cart",
            "update_cart_quantity",
            "clear_cart",
            "list_usuals",
            "save_usual",
            "remove_usual",
            "add_usual_to_cart",
        }
        assert expected.issubset(names)

    async def test_usuals_resource_and_prompts_registered(self, isolated_store):
        resources = await server.mcp.list_resources()
        uris = {str(r.uri) for r in resources}
        assert "wholefoods://usuals" in uris

        prompts = await server.mcp.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert {"add_grocery_list", "recipe_to_cart", "weekly_restock"}.issubset(prompt_names)

        isolated_store.save("milk", "B00MILK001", "Organic Whole Milk", category="dairy")
        payload = json.loads(server.resource_usuals())
        assert payload["count"] == 1
        assert payload["items"][0]["asin"] == "B00MILK001"


class TestUsualsTools:
    async def test_save_list_remove_usual_tools(self, isolated_store):
        res = json.loads(
            await server.save_usual(
                alias="eggs",
                asin="B00EGGS123",
                title="365 Organic Large Brown Eggs, 12 ct",
                category="dairy",
                default_quantity=1,
                last_price="$5.49",
                size="12 ct",
            )
        )
        assert res["saved"] is True
        assert res["item"]["asin"] == "B00EGGS123"

        listed = json.loads(await server.list_usuals(query="eggs"))
        assert listed["count"] == 1
        assert listed["items"][0]["alias"] == "eggs"

        removed = json.loads(await server.remove_usual("eggs"))
        assert removed["removed"] is True
        assert json.loads(await server.list_usuals())["count"] == 0

    async def test_add_usual_to_cart_deterministic_and_price_alert(self, isolated_store, monkeypatch):
        isolated_store.save(
            alias="oat milk",
            asin="B07OATMILK",
            title="Oatly Oatmilk, 64 fl oz",
            category="dairy",
            default_quantity=2,
            last_price="$4.00",
        )

        mock_add = AsyncMock(
            return_value=json.dumps(
                {
                    "added": "Oatly Oatmilk, 64 fl oz",
                    "asin": "B07OATMILK",
                    "price": "$5.50",
                    "quantity": 2,
                }
            )
        )
        monkeypatch.setattr(server, "add_to_cart", mock_add)

        result = json.loads(await server.add_usual_to_cart("oat milk"))
        mock_add.assert_awaited_once_with("B07OATMILK", quantity=2)
        assert result["added"] == "Oatly Oatmilk, 64 fl oz"
        assert result["times_ordered"] == 1
        assert "price_alert" in result
        assert isolated_store.get("oat milk")["last_price"] == "$5.50"

    async def test_add_usual_to_cart_refuses_ambiguous(self, isolated_store, monkeypatch):
        isolated_store.save("red apples", "B00APPLER1", "Organic Red Apples", tags=["apple"])
        isolated_store.save("green apples", "B00APPLEG1", "Organic Green Apples", tags=["apple"])

        mock_add = AsyncMock()
        monkeypatch.setattr(server, "add_to_cart", mock_add)

        result = json.loads(await server.add_usual_to_cart("apple"))
        assert result["error"] == "ambiguous_usual"
        assert len(result["candidates"]) == 2
        mock_add.assert_not_awaited()

    async def test_add_usual_to_cart_not_found(self, isolated_store):
        result = json.loads(await server.add_usual_to_cart("truffle oil"))
        assert result["error"] == "usual_not_found"


class TestSafetyGuardsAndSessionInspection:
    async def test_clear_cart_requires_confirmation(self, monkeypatch):
        fake_page = FakePage(
            eval_results=[
                {"captcha": False, "accountText": "Hello, Alex", "locationText": "Seattle 98109"},
                3,
            ]
        )
        monkeypatch.setattr(server, "_get_main_page", AsyncMock(return_value=fake_page))
        monkeypatch.setattr(server.asyncio, "sleep", AsyncMock())

        res = json.loads(await server.clear_cart(confirm=False))
        assert res["cleared"] is False
        assert res["requires_confirmation"] is True
        assert res["item_count"] == 3

    async def test_update_cart_quantity_zero_calls_remove(self, monkeypatch):
        mock_remove = AsyncMock(return_value=json.dumps({"removed": True, "asin": "B00TEST123"}))
        monkeypatch.setattr(server, "remove_from_cart", mock_remove)

        res = json.loads(await server.update_cart_quantity("b00test123", 0))
        mock_remove.assert_awaited_once_with("B00TEST123")
        assert res["removed"] is True

    async def test_update_cart_quantity_positive_replaces_item(self, monkeypatch):
        mock_remove = AsyncMock(return_value=json.dumps({"removed": True, "asin": "B00TEST123"}))
        mock_add = AsyncMock(
            return_value=json.dumps(
                {"added": "Organic Milk", "asin": "B00TEST123", "price": "$5.99", "quantity": 3}
            )
        )
        monkeypatch.setattr(server, "remove_from_cart", mock_remove)
        monkeypatch.setattr(server, "add_to_cart", mock_add)

        res = json.loads(await server.update_cart_quantity("B00TEST123", 3))
        assert res["updated"] is True
        assert res["quantity"] == 3

    async def test_add_to_cart_rejects_bad_quantity_and_asin(self):
        with pytest.raises(ValueError):
            await server.add_to_cart("B00TEST123", quantity=0)
        with pytest.raises(ValueError):
            await server.add_to_cart("B00TEST123", quantity=51)
        with pytest.raises(ValueError):
            await server.add_to_cart("bad!", quantity=1)

    async def test_inspect_page_state_detects_captcha_and_signin(self):
        captcha_url_page = FakePage(url="https://www.amazon.com/errors/validateCaptcha")
        state = await server._inspect_page_state(captcha_url_page)
        assert state["captcha_detected"] is True
        assert state["logged_in"] is False

        captcha_dom_page = FakePage(
            eval_results=[
                {"captcha": True, "accountText": None, "locationText": ""},
                {"captcha": True, "accountText": None, "locationText": ""},
            ]
        )
        state = await server._inspect_page_state(captcha_dom_page)
        assert state["captcha_detected"] is True
        with pytest.raises(RuntimeError, match="CAPTCHA"):
            await server._assert_session_ready(captcha_dom_page)

        signed_in_page = FakePage(
            eval_results=[
                {"captcha": False, "accountText": "Hello, Sam", "locationText": "San Francisco 94107"}
            ]
        )
        state = await server._assert_session_ready(signed_in_page)
        assert state["logged_in"] is True
        assert state["delivery_location"] == "San Francisco 94107"

    async def test_check_session_without_saved_state(self, tmp_path, isolated_store, monkeypatch):
        monkeypatch.setattr(server, "STORAGE_FILE", tmp_path / "missing_state.json")
        monkeypatch.setattr(server, "_context", None)

        res = json.loads(await server.check_session())
        assert res["logged_in"] is False
        assert res["state_file_exists"] is False
        assert "login()" in res["message"]

    async def test_logout_preserves_usuals(self, tmp_path, isolated_store, monkeypatch):
        state_file = tmp_path / "state.json"
        state_file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(server, "STORAGE_FILE", state_file)
        monkeypatch.setattr(server, "_browser", None)
        monkeypatch.setattr(server, "_context", None)
        isolated_store.save("bananas", "B00BANANA1", "Organic Bananas")

        res = json.loads(await server.logout())
        assert res["logged_out"] is True
        assert res["removed_state_file"] is True
        assert not state_file.exists()
        assert isolated_store.get("bananas") is not None
