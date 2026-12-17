"""Supabase access for the collector's tables (supabase/migrations/20261217_collector.sql).

Every function degrades quietly: with no Supabase config, or before the migration has run,
reads return None (meaning "table not available") and writes return 0, so the collector can
still run its other steps and say what it skipped.
"""
from typing import Any, Dict, List, Optional

from collector.shared.db import _get_client, _select_all, now_iso


def client():
    return _get_client()


def _table_rows(table: str, build=None) -> Optional[List[Dict[str, Any]]]:
    c = client()
    if c is None:
        return None
    try:
        return _select_all(lambda: (build(c.table(table).select("*")) if build else c.table(table).select("*")))
    except Exception as e:
        print(f"[collector] {table} not readable ({type(e).__name__}: {str(e)[:120]}); run the migration?")
        return None


def companies(statuses: Optional[List[str]] = None) -> Optional[List[Dict[str, Any]]]:
    return _table_rows("companies", (lambda q: q.in_("status", statuses)) if statuses else None)


def upsert(table: str, rows: List[Dict[str, Any]], on_conflict: str) -> int:
    c = client()
    if c is None or not rows:
        return 0
    try:
        for i in range(0, len(rows), 200):
            c.table(table).upsert(rows[i:i + 200], on_conflict=on_conflict).execute()
        return len(rows)
    except Exception as e:
        print(f"[collector] upsert {table} failed: {type(e).__name__}: {str(e)[:200]}")
        return 0


def insert_missing(table: str, rows: List[Dict[str, Any]], on_conflict: str) -> int:
    """Inserts rows whose key isn't there yet; never overwrites an existing row."""
    c = client()
    if c is None or not rows:
        return 0
    try:
        c.table(table).upsert(rows, on_conflict=on_conflict, ignore_duplicates=True).execute()
        return len(rows)
    except Exception as e:
        print(f"[collector] insert {table} failed: {type(e).__name__}: {str(e)[:200]}")
        return 0


def update_company(name: str, fields: Dict[str, Any]) -> bool:
    c = client()
    if c is None:
        return False
    try:
        c.table("companies").update(fields).eq("name", name).execute()
        return True
    except Exception as e:
        print(f"[collector] update company {name} failed: {type(e).__name__}: {str(e)[:120]}")
        return False


def rows(table: str) -> Optional[List[Dict[str, Any]]]:
    return _table_rows(table)


def delete_ids(table: str, ids: List[Any]) -> int:
    c = client()
    if c is None or not ids:
        return 0
    try:
        for i in range(0, len(ids), 100):
            c.table(table).delete().in_("id", ids[i:i + 100]).execute()
        return len(ids)
    except Exception as e:
        print(f"[collector] delete from {table} failed: {type(e).__name__}: {str(e)[:120]}")
        return 0


__all__ = ["client", "companies", "upsert", "insert_missing", "update_company", "rows", "delete_ids", "now_iso"]
