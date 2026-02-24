"""
WherePaper — main entrypoint.

Usage:
    python main.py                    # run once with full pipeline
    python main.py --dry-run          # fetch + filter but do not save or notify
    python main.py --inspect          # fetch + show match context + false-neg sample
    python main.py --lookback 168     # override lookback window (hours)
    python main.py --stats            # print database statistics and exit
    python main.py --recent 7         # show papers from last N days and exit
    python main.py --purge 90         # purge database entries older than N days

Intended to be called from cron:
    5 * * * * cd /opt/wherepaper && ./venv/bin/python main.py >> logs/cron.log 2>&1
"""

import argparse
import logging
import logging.handlers
import sys
from pathlib import Path

import yaml

from src.filter import OrgFilter
from src.notifier import build_notifier
from src.sources.arxiv import fetch_all_categories
from src.sources.semantic_scholar import SemanticScholarClient
from src.storage import PaperStore


# ---------------------------------------------------------------------------
# Config & logging helpers
# ---------------------------------------------------------------------------

def load_config(path: str = "config/config.yaml") -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def setup_logging(cfg: dict) -> None:
    log_cfg = cfg.get("logging", {})
    level_str = log_cfg.get("level", "INFO").upper()
    level = getattr(logging, level_str, logging.INFO)

    log_file = log_cfg.get("file", "logs/wherepaper.log")
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # Rotating file handler
    fh = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=log_cfg.get("max_bytes", 10 * 1024 * 1024),
        backupCount=log_cfg.get("backup_count", 5),
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)


def run_pipeline(cfg: dict, dry_run: bool = False) -> int:
    """
    Full pipeline: fetch → filter → dedup → notify → save.
    Returns the number of new papers found.
    """
    fetch_cfg = cfg.get("fetch", {})
    arxiv_categories = cfg.get("arxiv_categories", ["cs.AI", "cs.LG", "cs.CL"])
    org_config = cfg.get("organizations", {})
    s2_cfg = cfg.get("semantic_scholar", {})
    notif_cfg = cfg.get("notification", {"type": "console"})
    db_path = cfg.get("database", {}).get("path", "data/papers.db")
    min_notify = notif_cfg.get("min_papers_to_notify", 1)

    # 1. Fetch
    logger.info("=== WherePaper run started ===")
    papers = fetch_all_categories(
        categories=arxiv_categories,
        lookback_hours=fetch_cfg.get("lookback_hours", 30),
        max_results=fetch_cfg.get("max_results_per_category", 200),
        request_delay=fetch_cfg.get("request_delay_seconds", 3.0),
    )

    if not papers:
        logger.warning("No papers fetched from arXiv.")
        return 0

    # 2. Filter by org
    org_filter = OrgFilter(org_config)

    # Optional: Semantic Scholar affiliation enrichment
    affiliations_map: dict = {}
    if s2_cfg.get("enabled", False) and s2_cfg.get("enrich_on_match", False):
        logger.info("Semantic Scholar enrichment enabled — fetching affiliations …")
        s2_client = SemanticScholarClient(api_key=s2_cfg.get("api_key", ""))
        all_ids = [p.arxiv_id for p in papers]
        affiliations_map = s2_client.get_affiliations_bulk(all_ids)

    matched_papers = org_filter.filter_papers(papers, affiliations_map=affiliations_map or None)

    if not matched_papers:
        logger.info("No papers matched organization criteria.")
        return 0

    # 3. Deduplicate against database
    with PaperStore(db_path) as store:
        new_papers = store.filter_new(matched_papers)

        if not new_papers:
            logger.info("All %d matched papers are already known. Nothing to notify.", len(matched_papers))
            return 0

        logger.info("%d new paper(s) to notify.", len(new_papers))

        if dry_run:
            logger.info("[dry-run] Skipping save and notification.")
            _print_summary(new_papers)
            return len(new_papers)

        # 4. Notify
        if len(new_papers) >= min_notify:
            notifier = build_notifier(notif_cfg)
            notifier.notify(new_papers)
        else:
            logger.info(
                "Only %d paper(s), below min_papers_to_notify=%d. Skipping notification.",
                len(new_papers), min_notify,
            )

        # 5. Save (after notify so a crash during save doesn't suppress the notification)
        store.save_papers(new_papers)

    logger.info("=== WherePaper run complete. %d new paper(s). ===", len(new_papers))
    return len(new_papers)


def _print_summary(papers) -> None:
    """Quick summary print for dry-run mode."""
    print(f"\n{'─'*72}")
    print(f"  [dry-run] {len(papers)} paper(s) would be notified")
    print(f"{'─'*72}")
    for i, p in enumerate(papers, 1):
        orgs = ", ".join(p.matched_orgs)
        print(f"  [{i}] {p.title[:80]}")
        print(f"       Org(s): {orgs}  |  {p.url}\n")


def run_inspect(cfg: dict, lookback_hours: int, sample_size: int = 10) -> None:
    """
    Validation mode: fetch papers, show match context for positives,
    and sample non-matched papers for false-negative inspection.
    """
    import random
    from src.filter import OrgFilter
    from src.sources.arxiv import fetch_all_categories

    fetch_cfg = cfg.get("fetch", {})
    override_lookback = lookback_hours or fetch_cfg.get("lookback_hours", 30)
    categories = cfg.get("arxiv_categories", ["cs.AI", "cs.LG", "cs.CL"])
    org_config = cfg.get("organizations", {})

    print(f"\nFetching {len(categories)} categories, lookback={override_lookback}h …")
    papers = fetch_all_categories(
        categories=categories,
        lookback_hours=override_lookback,
        max_results=fetch_cfg.get("max_results_per_category", 200),
        request_delay=fetch_cfg.get("request_delay_seconds", 3.0),
    )
    print(f"Fetched {len(papers)} unique papers total.\n")

    org_filter = OrgFilter(org_config)
    matched = []
    unmatched = []
    for paper in papers:
        details = org_filter.match_paper_with_context(paper)
        if details:
            matched.append((paper, details))
        else:
            unmatched.append(paper)

    SEP = "─" * 72

    # ── Matched papers with context ──────────────────────────────────────────
    print(f"{SEP}")
    print(f"  MATCHED: {len(matched)} / {len(papers)} papers")
    print(f"{SEP}\n")

    for i, (paper, details) in enumerate(matched, 1):
        print(f"[{i}] {paper.title}")
        print(f"     {paper.url}")
        for d in details:
            print(f"     Org    : {d['org']}")
            print(f"     Trigger: \"{d['alias']}\"")
            print(f"     Context: {d['snippet']}")
        print()

    # ── Org breakdown ─────────────────────────────────────────────────────────
    from collections import Counter
    org_counts: Counter = Counter()
    for _, details in matched:
        for d in details:
            org_counts[d["org"]] += 1

    print(f"{SEP}")
    print("  ORG BREAKDOWN")
    print(f"{SEP}")
    for org, count in org_counts.most_common():
        print(f"  {count:3d}  {org}")
    print()

    # ── False-negative sample ─────────────────────────────────────────────────
    sample = random.sample(unmatched, min(sample_size, len(unmatched)))
    print(f"{SEP}")
    print(f"  FALSE-NEGATIVE CHECK: {sample_size} random non-matched papers")
    print(f"  (manually verify none of these are from tracked orgs)")
    print(f"{SEP}\n")
    for i, paper in enumerate(sample, 1):
        abstract_preview = paper.abstract[:200].replace("\n", " ")
        print(f"[{i}] {paper.title[:80]}")
        print(f"     {paper.url}")
        print(f"     {abstract_preview}…\n")

    # ── Match rate summary ────────────────────────────────────────────────────
    rate = len(matched) / len(papers) * 100 if papers else 0
    print(f"{SEP}")
    print(f"  SUMMARY: {len(matched)}/{len(papers)} matched ({rate:.1f}% match rate)")
    print(f"  Lookback: {override_lookback}h | Categories: {', '.join(categories)}")
    print(f"{SEP}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="WherePaper — monitor arXiv for papers from top AI orgs"
    )
    parser.add_argument(
        "--config", default="config/config.yaml", help="Path to config YAML"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Fetch and filter but do not save or notify"
    )
    parser.add_argument(
        "--inspect", action="store_true",
        help="Show match context + false-negative sample (for validation)"
    )
    parser.add_argument(
        "--lookback", type=int, metavar="HOURS",
        help="Override lookback window in hours (default: from config)"
    )
    parser.add_argument(
        "--sample", type=int, metavar="N", default=10,
        help="Number of non-matched papers to sample in --inspect mode (default: 10)"
    )
    parser.add_argument(
        "--stats", action="store_true",
        help="Print database stats and exit"
    )
    parser.add_argument(
        "--recent", type=int, metavar="DAYS",
        help="Show papers fetched in the last N days and exit"
    )
    parser.add_argument(
        "--purge", type=int, metavar="DAYS",
        help="Purge database entries older than N days and exit"
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg)

    db_path = cfg.get("database", {}).get("path", "data/papers.db")

    if args.stats:
        with PaperStore(db_path) as store:
            stats = store.stats()
        print(f"Database: {db_path}")
        for k, v in stats.items():
            print(f"  {k}: {v}")
        return

    if args.recent is not None:
        with PaperStore(db_path) as store:
            rows = store.get_recent(days=args.recent)
        print(f"\n{len(rows)} paper(s) in the last {args.recent} day(s):\n")
        for r in rows:
            import json
            orgs = ", ".join(json.loads(r["matched_orgs"]))
            print(f"  [{r['published_at'][:10]}] {r['title'][:70]}")
            print(f"    Org(s): {orgs}  |  {r['url']}\n")
        return

    if args.purge is not None:
        with PaperStore(db_path) as store:
            n = store.purge_older_than(days=args.purge)
        print(f"Purged {n} papers older than {args.purge} days.")
        return

    if args.inspect:
        run_inspect(cfg, lookback_hours=args.lookback or 0, sample_size=args.sample)
        return

    # Pass --lookback override into config if provided
    if args.lookback:
        cfg.setdefault("fetch", {})["lookback_hours"] = args.lookback

    run_pipeline(cfg, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
