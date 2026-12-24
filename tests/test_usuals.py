"""Offline unit tests for usuals.UsualsStore."""

import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from usuals import UsualsStore, normalize_alias, normalize_asin


def test_normalize_alias_and_asin():
    assert normalize_alias("  Oat   Milk  ") == "oat milk"
    assert normalize_asin(" b07fyykkqk ") == "B07FYYKKQK"

    with pytest.raises(ValueError):
        normalize_alias("   ")
    with pytest.raises(ValueError):
        normalize_asin("bad-asin!")
    with pytest.raises(ValueError):
        normalize_asin("123")


def test_save_get_update_remove_roundtrip(tmp_path):
    store = UsualsStore(tmp_path / "usuals.json")
    assert store.all_items() == []

    saved = store.save(
        alias="Oat Milk",
        asin="b07fyykkqk",
        title="Oatly Original Oatmilk, 64 fl oz",
        category="Dairy",
        default_quantity=2,
        last_price="$4.99",
        size="64 fl oz",
        notes="Unsweetened or original",
        tags=["milk", "Oatly", "milk"],
    )
    assert saved["alias"] == "oat milk"
    assert saved["asin"] == "B07FYYKKQK"
    assert saved["category"] == "dairy"
    assert saved["default_quantity"] == 2
    assert saved["tags"] == ["milk", "oatly"]
    assert saved["times_ordered"] == 0

    # File permissions should be owner-only on POSIX
    mode = stat.S_IMODE(os.stat(store.path).st_mode)
    assert mode == 0o600

    # Lookup by alias or ASIN
    assert store.get("OAT MILK")["asin"] == "B07FYYKKQK"
    assert store.get("b07fyykkqk")["alias"] == "oat milk"

    # Update preserves created_at and times_ordered
    store.record_order("oat milk", live_price="$5.29")
    updated = store.save(
        alias="oat milk",
        asin="B07FYYKKQK",
        title="Oatly Original Oatmilk, 64 fl oz",
        category="beverages",
        default_quantity=1,
    )
    assert updated["times_ordered"] == 1
    assert updated["last_price"] == "$5.29"
    assert updated["created_at"] == saved["created_at"]
    assert updated["category"] == "beverages"

    # Remove by ASIN
    removed = store.remove("B07FYYKKQK")
    assert removed is not None
    assert removed["alias"] == "oat milk"
    assert store.all_items() == []
    assert store.remove("nonexistent") is None


def test_search_ranking_and_resolve_disambiguation(tmp_path):
    store = UsualsStore(tmp_path / "usuals.json")
    store.save("honeycrisp apples", "B00APPLE01", "Organic Honeycrisp Apples", category="produce", tags=["apple"])
    store.save("gala apples", "B00APPLE02", "Organic Gala Apples", category="produce", tags=["apple"])
    store.save("bananas", "B00BANANA1", "Organic Bananas", category="produce", default_quantity=5)
    store.save("eggs", "B00EGGS001", "Vital Farms Pasture-Raised Eggs, 12 ct", category="dairy")

    # Category filter
    dairy = store.search(category="dairy")
    assert [i["alias"] for i in dairy] == ["eggs"]

    # Exact alias resolves unambiguously
    matched, candidates = store.resolve("honeycrisp apples")
    assert matched is not None
    assert matched["asin"] == "B00APPLE01"
    assert len(candidates) == 1

    # Single fuzzy match resolves unambiguously
    matched, candidates = store.resolve("vital farms")
    assert matched is not None
    assert matched["alias"] == "eggs"

    # Ambiguous fuzzy match returns None + both candidates
    matched, candidates = store.resolve("apple")
    assert matched is None
    assert len(candidates) == 2
    assert {c["asin"] for c in candidates} == {"B00APPLE01", "B00APPLE02"}

    # Missing item
    matched, candidates = store.resolve("sourdough")
    assert matched is None
    assert candidates == []


def test_env_override_path(tmp_path, monkeypatch):
    custom_file = tmp_path / "custom" / "my_usuals.json"
    monkeypatch.setenv("WF_USUALS_FILE", str(custom_file))
    store = UsualsStore()
    store.save("coffee", "B00COFFEE1", "Allegro Whole Bean Coffee", category="pantry")
    assert custom_file.exists()
    assert store.get("coffee")["asin"] == "B00COFFEE1"
