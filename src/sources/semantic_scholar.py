"""
Semantic Scholar API enrichment.

Given an arXiv ID, fetches structured author affiliation data from the
Semantic Scholar Graph API.  Used as an optional secondary source to
verify / enrich papers that matched by keyword search.

Free-tier rate limits:
  - Without API key: ~100 requests / 5 minutes
  - With API key   : 1 request / second

Docs: https://api.semanticscholar.org/api-docs/
"""

import logging
import time
from typing import Optional

import requests

logger = logging.getLogger(__name__)

S2_API_BASE = "https://api.semanticscholar.org/graph/v1"
_FIELDS = "authors,authors.affiliations,externalIds,year,publicationDate"


class SemanticScholarClient:
    def __init__(self, api_key: str = "", request_delay: float = 1.1):
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "WherePaper/0.1"
        if api_key:
            self._session.headers["x-api-key"] = api_key
        # With key: 1 req/s  |  Without: be conservative (~3 req/s max)
        self._delay = request_delay if api_key else 2.0

    def get_affiliations_for_arxiv(self, arxiv_id: str) -> list[str]:
        """
        Return a flat list of affiliation strings for all authors of the paper
        identified by arxiv_id.  Returns [] on any error.
        """
        time.sleep(self._delay)
        url = f"{S2_API_BASE}/paper/arXiv:{arxiv_id}"
        try:
            resp = self._session.get(url, params={"fields": _FIELDS}, timeout=10)
            if resp.status_code == 404:
                logger.debug("S2: paper not found for arXiv:%s", arxiv_id)
                return []
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning("S2 request failed for %s: %s", arxiv_id, e)
            return []

        data = resp.json()
        affiliations: list[str] = []
        for author in data.get("authors", []):
            for aff in author.get("affiliations", []):
                name = (aff if isinstance(aff, str) else aff.get("name", "")).strip()
                if name:
                    affiliations.append(name)

        return affiliations

    def get_affiliations_bulk(
        self, arxiv_ids: list[str]
    ) -> dict[str, list[str]]:
        """
        Fetch affiliations for multiple arXiv IDs.
        Returns a dict mapping arxiv_id -> [affiliation strings].
        """
        result: dict[str, list[str]] = {}
        for arxiv_id in arxiv_ids:
            result[arxiv_id] = self.get_affiliations_for_arxiv(arxiv_id)
        return result
