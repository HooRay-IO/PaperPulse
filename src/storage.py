"""
SQLite storage layer.

Responsibilities:
  - Initialize the database schema on first run
  - Deduplicate papers (by arxiv_id) so we only notify once per paper
  - Persist matched papers for audit / re-query
  - Optional: data retention cleanup
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from src.sources.arxiv import Paper

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    arxiv_id        TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    abstract        TEXT NOT NULL,
    authors         TEXT NOT NULL,   -- JSON array
    categories      TEXT NOT NULL,   -- JSON array
    matched_orgs    TEXT NOT NULL,   -- JSON array
    published_at    TEXT NOT NULL,   -- ISO-8601 UTC
    updated_at      TEXT NOT NULL,
    url             TEXT NOT NULL,
    fetched_at      TEXT NOT NULL    -- when we first saw this paper
);

CREATE INDEX IF NOT EXISTS idx_published ON papers(published_at);
CREATE INDEX IF NOT EXISTS idx_fetched   ON papers(fetched_at);
"""


class PaperStore:
    def __init__(self, db_path: str):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        logger.debug("Opened database at %s", path.resolve())

    def _init_schema(self) -> None:
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def is_known(self, arxiv_id: str) -> bool:
        """Return True if this paper has been seen before."""
        cur = self._conn.execute(
            "SELECT 1 FROM papers WHERE arxiv_id = ?", (arxiv_id,)
        )
        return cur.fetchone() is not None

    def filter_new(self, papers: list[Paper]) -> list[Paper]:
        """
        Return only papers not yet stored.
        Does NOT write anything to the database.
        """
        new = [p for p in papers if not self.is_known(p.arxiv_id)]
        logger.info(
            "Dedup: %d new out of %d matched papers", len(new), len(papers)
        )
        return new

    def save_papers(self, papers: list[Paper]) -> None:
        """Persist a list of Paper objects.  Silently skips duplicates."""
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                p.arxiv_id,
                p.title,
                p.abstract,
                json.dumps(p.authors),
                json.dumps(p.categories),
                json.dumps(p.matched_orgs),
                p.published.isoformat(),
                p.updated.isoformat(),
                p.url,
                now,
            )
            for p in papers
        ]
        self._conn.executemany(
            """
            INSERT OR IGNORE INTO papers
              (arxiv_id, title, abstract, authors, categories,
               matched_orgs, published_at, updated_at, url, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        logger.info("Saved %d papers to database", len(papers))

    def get_recent(self, days: int = 7) -> list[dict]:
        """Retrieve papers fetched within the last N days (for debugging/review)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self._conn.execute(
            "SELECT * FROM papers WHERE fetched_at >= ? ORDER BY published_at DESC",
            (cutoff,),
        )
        rows = cur.fetchall()
        return [dict(r) for r in rows]

    def purge_older_than(self, days: int) -> int:
        """Delete papers older than N days.  Returns number of rows deleted."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        cur = self._conn.execute(
            "DELETE FROM papers WHERE fetched_at < ?", (cutoff,)
        )
        self._conn.commit()
        logger.info("Purged %d papers older than %d days", cur.rowcount, days)
        return cur.rowcount

    def stats(self) -> dict:
        """Return basic statistics about the database."""
        cur = self._conn.execute("SELECT COUNT(*) as total FROM papers")
        total = cur.fetchone()["total"]
        cur = self._conn.execute(
            "SELECT MIN(published_at) as oldest, MAX(published_at) as newest FROM papers"
        )
        row = cur.fetchone()
        return {
            "total_papers": total,
            "oldest_published": row["oldest"],
            "newest_published": row["newest"],
        }

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
