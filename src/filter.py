"""
Organization filter.

Determines whether a Paper belongs to any tracked organization by searching
for organization name strings in:
  1. The paper abstract (primary - most papers name their org in abstract)
  2. A provided list of affiliation strings (from Semantic Scholar enrichment)

Matching is case-insensitive substring matching.  This catches ~90% of papers
from major AI orgs since they consistently mention their institution.
"""

import logging
import re
from typing import Optional

from src.sources.arxiv import Paper

logger = logging.getLogger(__name__)


def _make_pattern(alias: str) -> re.Pattern:
    """Compile a case-insensitive pattern for an alias.

    Short aliases (≤ 6 chars) get word boundaries to prevent matching inside
    longer tokens (e.g. "CMU" should not match "cxcscmu" or "CMU-MOSI").
    Multi-word aliases allow flexible internal whitespace.
    """
    escaped = re.escape(alias).replace(r"\ ", r"\s+")
    if len(alias) <= 6:
        escaped = r"\b" + escaped + r"\b"
    return re.compile(escaped, re.IGNORECASE)


# Authorship indicator patterns (prepended/appended near org name).
# A match here strongly suggests the paper is authored by the org,
# rather than merely citing the org's model/benchmark.
# Each pattern is matched within a window of characters around the org mention.
_AUTHORSHIP_SIGNALS = re.compile(
    r"""
    \b(
        # Nouns following org name: "OpenAI researchers", "DeepMind team"
        researchers? | team | authors? | scientists? | engineers? | lab | labs |
        collaboration | collaborators? |

        # Verbs following org name (org as subject/actor):
        # "DeepMind presents", "Meta AI introduces", "Google releases"
        presents? | proposes? | introduces? | demonstrates? | releases? |
        develops? | designs? | trains? | investigates? | studies | shows? |

        # Prepositions before org indicating source/affiliation:
        # "from OpenAI", "at DeepMind", "by Google Research"
        # "between OpenAI and DeepMind" (collaboration)
        # Note: "on" excluded — "on DeepMind Control Suite" = citation
        from | at | by | between
    )\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Window (chars) around org mention to search for authorship signals.
# Smaller window = fewer false positives from same-paragraph mentions.
_AUTHORSHIP_WINDOW = 50

# Possessive/product patterns that indicate the org is being CITED, not authored by.
# If the org match is immediately followed by 's <Capitalised word>, it's likely a citation.
_CITATION_POSSESSIVE = re.compile(r"'s\s+[A-Z]")


def _has_authorship_context(text: str, match: re.Match) -> bool:
    """
    Return True if the match appears in an authorship context.

    Checks a window of _AUTHORSHIP_WINDOW characters on each side of the match
    for authorship signal words.  Also rejects clear citation patterns like
    "OpenAI's GPT" (possessive followed by a capitalised product name).
    """
    start = max(0, match.start() - _AUTHORSHIP_WINDOW)
    end = min(len(text), match.end() + _AUTHORSHIP_WINDOW)
    window = text[start:end]

    # Reject possessive citation: e.g. "OpenAI's Whisper"
    after = text[match.end(): match.end() + 30]
    if _CITATION_POSSESSIVE.match(after):
        return False

    return bool(_AUTHORSHIP_SIGNALS.search(window))


class OrgFilter:
    """
    Filters papers by organization.

    Two-stage matching:
    1. Find org name anywhere in abstract (broad recall).
    2. Check for authorship signals near the match (improves precision).

    Config expects a dict shaped like:
        {
            "Google DeepMind": ["Google DeepMind", "DeepMind", "Google Brain"],
            "OpenAI": ["OpenAI"],
            ...
        }
    """

    def __init__(self, org_config: dict[str, list[str]], require_authorship: bool = True):
        # Pre-compile patterns for performance
        self._patterns: dict[str, list[re.Pattern]] = {}
        for org_name, aliases in org_config.items():
            if not aliases:  # guard against YAML keys with only comments
                continue
            self._patterns[org_name] = [_make_pattern(a) for a in aliases]
        self._require_authorship = require_authorship
        logger.debug(
            "OrgFilter loaded %d organizations (require_authorship=%s)",
            len(self._patterns), require_authorship,
        )

    def match_paper(
        self,
        paper: Paper,
        extra_affiliations: Optional[list[str]] = None,
    ) -> list[str]:
        """
        Return list of matched organization display names for this paper.
        Sets paper.matched_orgs in-place as well.
        """
        matches, _ = self._match_with_context(paper, extra_affiliations)
        paper.matched_orgs = matches
        return matches

    def match_paper_with_context(
        self,
        paper: Paper,
        extra_affiliations: Optional[list[str]] = None,
    ) -> list[dict]:
        """
        Like match_paper but also returns match context for inspection.

        Returns a list of dicts:
            {"org": str, "alias": str, "snippet": str}
        """
        _, details = self._match_with_context(paper, extra_affiliations)
        paper.matched_orgs = [d["org"] for d in details]
        return details

    def _match_with_context(
        self,
        paper: Paper,
        extra_affiliations: Optional[list[str]] = None,
        snippet_radius: int = 60,
    ) -> tuple[list[str], list[dict]]:
        # Keep abstract and S2 affiliation text separate.
        # Authorship check only applies to abstract matches.
        # S2 affiliation strings are already confirmed authorship — no check needed.
        abstract_text = paper.abstract
        affil_text = (" " + " ".join(extra_affiliations)) if extra_affiliations else ""
        search_text = abstract_text + affil_text
        abstract_len = len(abstract_text)

        matched_orgs: list[str] = []
        details: list[dict] = []

        for org_name, patterns in self._patterns.items():
            for pat in patterns:
                # Find ALL occurrences; we may need to check each for authorship
                for m in pat.finditer(search_text):
                    # Only apply authorship check to matches within the abstract.
                    # Matches inside extra_affiliations (S2 data) are pre-verified.
                    in_abstract = m.start() < abstract_len
                    if self._require_authorship and in_abstract and not _has_authorship_context(
                        search_text, m
                    ):
                        logger.debug(
                            "  Paper %s: org '%s' found but no authorship signal — skipping",
                            paper.arxiv_id, org_name,
                        )
                        continue

                    matched_orgs.append(org_name)
                    start = max(0, m.start() - snippet_radius)
                    end = min(len(search_text), m.end() + snippet_radius)
                    snippet = search_text[start:end].replace("\n", " ").strip()
                    if start > 0:
                        snippet = "…" + snippet
                    if end < len(search_text):
                        snippet = snippet + "…"
                    details.append({
                        "org": org_name,
                        "alias": m.group(0),
                        "snippet": snippet,
                    })
                    logger.debug(
                        "  Paper %s matched org '%s' via '%s'",
                        paper.arxiv_id, org_name, m.group(0),
                    )
                    break  # only count each org once per alias; move to next org

                if org_name in matched_orgs:
                    break  # already matched this org via one alias, skip others

        return matched_orgs, details

    def filter_papers(
        self,
        papers: list[Paper],
        affiliations_map: Optional[dict[str, list[str]]] = None,
    ) -> list[Paper]:
        """
        Filter a list of papers, returning only those matching at least one org.

        Args:
            papers:            list of Paper objects
            affiliations_map:  optional dict arxiv_id -> [affiliation strings]
                               from Semantic Scholar enrichment
        """
        matched_papers: list[Paper] = []
        for paper in papers:
            extra = (affiliations_map or {}).get(paper.arxiv_id)
            orgs = self.match_paper(paper, extra_affiliations=extra)
            if orgs:
                matched_papers.append(paper)

        logger.info(
            "Filter: %d / %d papers matched org criteria",
            len(matched_papers),
            len(papers),
        )
        return matched_papers
