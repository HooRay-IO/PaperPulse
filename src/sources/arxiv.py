"""
arXiv API fetcher.

Uses the arXiv Atom API (https://arxiv.org/help/api) to query recent papers
by category, returning a list of Paper dataclass instances.

Rate limit: arXiv asks for >= 3 seconds between requests.
"""

import time
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Optional

import requests

logger = logging.getLogger(__name__)

# Atom namespace used in arXiv API responses
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "dc": "http://purl.org/dc/elements/1.1/",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}

ARXIV_API_BASE = "http://export.arxiv.org/api/query"


@dataclass
class Paper:
    arxiv_id: str           # e.g. "2401.12345"
    title: str
    abstract: str
    authors: list[str]      # plain author name strings
    categories: list[str]   # e.g. ["cs.AI", "cs.LG"]
    published: datetime     # UTC
    updated: datetime       # UTC
    url: str                # canonical abs URL
    matched_orgs: list[str] = field(default_factory=list)  # filled by filter


def _parse_datetime(dt_str: str) -> datetime:
    """Parse ISO-8601 datetime from arXiv, always returns UTC-aware datetime."""
    # arXiv format: "2024-01-15T18:00:00Z"
    dt_str = dt_str.strip()
    if dt_str.endswith("Z"):
        dt_str = dt_str[:-1] + "+00:00"
    return datetime.fromisoformat(dt_str).astimezone(timezone.utc)


def _extract_arxiv_id(url_or_id: str) -> str:
    """Normalize an arXiv ID from a URL.

    Handles both new-style (2401.12345v2) and old-style (hep-ph/9901001v1) IDs.
    """
    import re
    # Strip known base URL prefixes
    for prefix in ("http://arxiv.org/abs/", "https://arxiv.org/abs/"):
        if url_or_id.startswith(prefix):
            url_or_id = url_or_id[len(prefix):]
            break
    url_or_id = url_or_id.rstrip("/")
    # Strip trailing version suffix (e.g. v2, v12) from the last component
    url_or_id = re.sub(r"v\d+$", "", url_or_id)
    return url_or_id


def fetch_category(
    category: str,
    lookback_hours: int = 30,
    max_results: int = 200,
    request_delay: float = 3.0,
    session: Optional[requests.Session] = None,
) -> list[Paper]:
    """
    Fetch recent papers from a single arXiv category.

    Args:
        category:       arXiv category string, e.g. "cs.AI"
        lookback_hours: only return papers published within this window
        max_results:    upper bound on papers fetched per API call
        request_delay:  seconds to sleep before making the request (rate limit)
        session:        optional requests.Session (for connection reuse)

    Returns:
        List of Paper objects published within the lookback window.
    """
    if session is None:
        session = requests.Session()

    # polite delay
    time.sleep(request_delay)

    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)

    params = {
        "search_query": f"cat:{category}",
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": max_results,
        "start": 0,
    }

    logger.info("Fetching arXiv category %s (max_results=%d)", category, max_results)
    try:
        resp = session.get(ARXIV_API_BASE, params=params, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as e:
        logger.error("arXiv API request failed for %s: %s", category, e)
        return []

    return _parse_feed(resp.text, cutoff, category)


def _parse_feed(xml_text: str, cutoff: datetime, source_category: str) -> list[Paper]:
    """Parse arXiv Atom XML and return Paper objects newer than cutoff."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        logger.error("Failed to parse arXiv XML: %s", e)
        return []

    papers = []
    for entry in root.findall("atom:entry", NS):
        try:
            paper = _parse_entry(entry)
        except Exception as e:
            logger.warning("Skipping malformed entry: %s", e)
            continue

        if paper.published < cutoff:
            # Entries are sorted newest-first; once we hit older papers we can stop
            break

        papers.append(paper)

    logger.info(
        "  category %s: %d papers within lookback window", source_category, len(papers)
    )
    return papers


def _parse_entry(entry: ET.Element) -> Paper:
    """Parse a single <entry> element into a Paper."""

    def text(tag: str, ns_key: str = "atom") -> str:
        el = entry.find(f"{ns_key}:{tag}", NS)
        return (el.text or "").strip() if el is not None else ""

    # arXiv ID comes from the <id> element (a URL)
    raw_id = text("id")
    arxiv_id = _extract_arxiv_id(raw_id)

    title = " ".join(text("title").split())  # normalize whitespace
    abstract = " ".join(text("summary").split())

    authors = [
        " ".join((a.find("atom:name", NS).text or "").split())
        for a in entry.findall("atom:author", NS)
        if a.find("atom:name", NS) is not None
    ]

    categories = [
        c.get("term", "")
        for c in entry.findall("atom:category", NS)
        if c.get("term")
    ]

    published = _parse_datetime(text("published"))
    updated = _parse_datetime(text("updated"))

    url = f"https://arxiv.org/abs/{arxiv_id}"

    return Paper(
        arxiv_id=arxiv_id,
        title=title,
        abstract=abstract,
        authors=authors,
        categories=categories,
        published=published,
        updated=updated,
        url=url,
    )


def fetch_all_categories(
    categories: list[str],
    lookback_hours: int = 30,
    max_results: int = 200,
    request_delay: float = 3.0,
) -> list[Paper]:
    """
    Fetch papers from multiple arXiv categories, deduplicating by arxiv_id.

    Returns a deduplicated list sorted by published date (newest first).
    """
    session = requests.Session()
    session.headers["User-Agent"] = "WherePaper/0.1 (paper monitoring tool)"

    seen_ids: set[str] = set()
    all_papers: list[Paper] = []

    for cat in categories:
        papers = fetch_category(
            category=cat,
            lookback_hours=lookback_hours,
            max_results=max_results,
            request_delay=request_delay,
            session=session,
        )
        for p in papers:
            if p.arxiv_id not in seen_ids:
                seen_ids.add(p.arxiv_id)
                all_papers.append(p)

    all_papers.sort(key=lambda p: p.published, reverse=True)
    logger.info("Total unique papers fetched: %d", len(all_papers))
    return all_papers
