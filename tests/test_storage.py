"""Unit tests for SQLite storage layer."""

import sys
import os
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from datetime import datetime, timezone
from src.storage import PaperStore
from src.sources.arxiv import Paper


def make_paper(arxiv_id: str, org: str = "OpenAI") -> Paper:
    return Paper(
        arxiv_id=arxiv_id,
        title=f"Paper {arxiv_id}",
        abstract="Abstract text.",
        authors=["Alice"],
        categories=["cs.AI"],
        published=datetime.now(timezone.utc),
        updated=datetime.now(timezone.utc),
        url=f"https://arxiv.org/abs/{arxiv_id}",
        matched_orgs=[org],
    )


def test_save_and_is_known():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        p = make_paper("2401.00001")
        assert not store.is_known("2401.00001")
        store.save_papers([p])
        assert store.is_known("2401.00001")


def test_dedup_filter_new():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        p1 = make_paper("2401.00001")
        p2 = make_paper("2401.00002")
        store.save_papers([p1])

        # Only p2 should come back as new
        new = store.filter_new([p1, p2])
        assert len(new) == 1
        assert new[0].arxiv_id == "2401.00002"


def test_save_idempotent():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        p = make_paper("2401.00001")
        store.save_papers([p])
        store.save_papers([p])  # second insert should be silently ignored
        stats = store.stats()
        assert stats["total_papers"] == 1


def test_stats_empty():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        s = store.stats()
        assert s["total_papers"] == 0
        assert s["oldest_published"] is None


def test_get_recent():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        store.save_papers([make_paper("2401.00001"), make_paper("2401.00002")])
        rows = store.get_recent(days=7)
        assert len(rows) == 2
        # All rows should have expected keys
        assert "title" in rows[0]
        assert "matched_orgs" in rows[0]


def test_purge():
    import json, sqlite3
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    with PaperStore(db_path) as store:
        # Save a paper with an artificially old fetched_at timestamp
        p = make_paper("2401.00001")
        store.save_papers([p])
        # Manually set fetched_at to 100 days ago
        conn = store._conn
        conn.execute(
            "UPDATE papers SET fetched_at = '2020-01-01T00:00:00+00:00' WHERE arxiv_id = ?",
            ("2401.00001",)
        )
        conn.commit()

        deleted = store.purge_older_than(days=30)
        assert deleted == 1
        assert store.stats()["total_papers"] == 0


if __name__ == "__main__":
    import traceback
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {e}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
