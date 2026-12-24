"""
Local "usuals" (preferred staples) registry for Whole Foods MCP.

Stores recurring grocery items keyed by a human-friendly alias and stable
Amazon ASIN so agents can reorder exact products deterministically without
search drift.

Storage location defaults to ``~/.config/whole-foods-mcp/usuals.json``
(outside the git repository and separate from browser auth cookies) and can
be overridden via the ``WF_USUALS_FILE`` environment variable.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_USUALS_FILE = Path.home() / ".config" / "whole-foods-mcp" / "usuals.json"
ASIN_RE = re.compile(r"^[A-Z0-9]{5,20}$")


def get_usuals_path() -> Path:
    """Resolve the active path for the usuals JSON store."""
    override = os.environ.get("WF_USUALS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_USUALS_FILE


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_alias(alias: str) -> str:
    """Normalize an alias for consistent lookup and deduplication."""
    cleaned = " ".join(alias.strip().lower().split())
    if not cleaned:
        raise ValueError("Alias cannot be empty.")
    return cleaned


def normalize_asin(asin: str) -> str:
    """Normalize and validate an Amazon ASIN."""
    cleaned = asin.strip().upper()
    if not ASIN_RE.match(cleaned):
        raise ValueError(
            f"Invalid ASIN '{asin}'. Expected an alphanumeric Amazon ASIN (e.g. B07FYYKKQK)."
        )
    return cleaned


def _normalize_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        t = " ".join(str(raw).strip().lower().split())
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


class UsualsStore:
    """File-backed JSON store for preferred Whole Foods grocery items."""

    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = path

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else get_usuals_path()

    def _read_raw(self) -> dict[str, Any]:
        p = self.path
        if not p.exists():
            return {"version": 1, "items": {}}
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            return {"version": 1, "items": {}}
        return data

    def _write_raw(self, data: dict[str, Any]) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".usuals_", suffix=".tmp", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, p)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def all_items(self) -> list[dict[str, Any]]:
        """Return all saved usuals sorted by category then alias."""
        items = list(self._read_raw()["items"].values())
        items.sort(key=lambda item: (item.get("category", "other"), item.get("alias", "")))
        return items

    def get(self, alias_or_asin: str) -> dict[str, Any] | None:
        """Exact lookup by normalized alias or ASIN."""
        raw = alias_or_asin.strip()
        if not raw:
            return None
        items = self._read_raw()["items"]

        key = " ".join(raw.lower().split())
        if key in items:
            return items[key]

        upper = raw.upper()
        for item in items.values():
            if item.get("asin") == upper:
                return item
        return None

    def save(
        self,
        alias: str,
        asin: str,
        title: str,
        *,
        category: str = "other",
        default_quantity: int = 1,
        last_price: str = "",
        size: str = "",
        notes: str = "",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create or update a preferred Whole Foods item."""
        norm_alias = normalize_alias(alias)
        norm_asin = normalize_asin(asin)
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Title cannot be empty.")
        if default_quantity < 1 or default_quantity > 50:
            raise ValueError("default_quantity must be between 1 and 50.")

        norm_category = " ".join(category.strip().lower().split()) or "other"
        now = _utc_now()

        data = self._read_raw()
        existing = data["items"].get(norm_alias)

        entry = {
            "alias": norm_alias,
            "asin": norm_asin,
            "title": clean_title,
            "category": norm_category,
            "default_quantity": int(default_quantity),
            "last_price": last_price.strip() if last_price else (existing.get("last_price", "") if existing else ""),
            "size": size.strip() if size else (existing.get("size", "") if existing else ""),
            "notes": notes.strip() if notes else (existing.get("notes", "") if existing else ""),
            "tags": _normalize_tags(tags) if tags is not None else (existing.get("tags", []) if existing else []),
            "times_ordered": int(existing.get("times_ordered", 0)) if existing else 0,
            "created_at": existing.get("created_at", now) if existing else now,
            "updated_at": now,
        }

        data["items"][norm_alias] = entry
        self._write_raw(data)
        return entry

    def remove(self, alias_or_asin: str) -> dict[str, Any] | None:
        """Remove a saved usual by alias or ASIN. Returns removed entry or None."""
        raw = alias_or_asin.strip()
        if not raw:
            return None
        data = self._read_raw()
        items = data["items"]

        key = " ".join(raw.lower().split())
        if key in items:
            removed = items.pop(key)
            self._write_raw(data)
            return removed

        upper = raw.upper()
        for k, item in list(items.items()):
            if item.get("asin") == upper:
                removed = items.pop(k)
                self._write_raw(data)
                return removed

        return None

    def record_order(self, alias: str, live_price: str = "") -> dict[str, Any] | None:
        """Increment order counter and refresh last_price after a successful cart add."""
        norm_alias = normalize_alias(alias)
        data = self._read_raw()
        entry = data["items"].get(norm_alias)
        if not entry:
            return None
        entry["times_ordered"] = int(entry.get("times_ordered", 0)) + 1
        if live_price and live_price.strip():
            entry["last_price"] = live_price.strip()
        entry["updated_at"] = _utc_now()
        self._write_raw(data)
        return entry

    def search(self, query: str = "", category: str = "") -> list[dict[str, Any]]:
        """Search saved usuals by optional query and/or category, ranked by relevance."""
        items = self.all_items()
        norm_cat = " ".join(category.strip().lower().split()) if category else ""
        if norm_cat:
            items = [i for i in items if i.get("category", "") == norm_cat]

        q = " ".join(query.strip().lower().split())
        if not q:
            return items

        tokens = [t for t in q.split(" ") if t]
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in items:
            alias = item.get("alias", "").lower()
            asin = item.get("asin", "").lower()
            title = item.get("title", "").lower()
            notes = item.get("notes", "").lower()
            tags = [t.lower() for t in item.get("tags", [])]
            haystack = " ".join([alias, asin, title, notes, *tags])

            score = 0
            if q == alias or q == asin:
                score = 100
            elif q in tags:
                score = 90
            elif alias.startswith(q):
                score = 80
            elif q in alias:
                score = 70
            elif any(q in t for t in tags):
                score = 60
            elif q in title:
                score = 50
            elif all(tok in haystack for tok in tokens):
                score = 40
            elif any(tok in alias or tok in tags for tok in tokens):
                score = 25

            if score > 0:
                scored.append((score, item))

        scored.sort(key=lambda pair: (-pair[0], pair[1].get("alias", "")))
        return [item for _, item in scored]

    def resolve(self, alias_or_query: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Resolve a user phrase to a single unambiguous usual or return candidates.

        Returns ``(matched_item, candidates)``:
        - Exact alias or ASIN match -> ``(item, [item])``
        - Single fuzzy match -> ``(item, [item])``
        - Multiple fuzzy matches -> ``(None, candidates)`` (caller should disambiguate)
        - No match -> ``(None, [])``
        """
        exact = self.get(alias_or_query)
        if exact is not None:
            return exact, [exact]

        candidates = self.search(query=alias_or_query)
        if len(candidates) == 1:
            return candidates[0], candidates
        return None, candidates
