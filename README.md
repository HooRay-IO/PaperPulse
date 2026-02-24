# PaperPulse

> **Stay on the pulse of frontier AI research — automatically.**

PaperPulse watches arXiv around the clock and surfaces new ML/AI papers from
the organizations that matter most to you: OpenAI, Google DeepMind, Meta AI,
Anthropic, Microsoft Research, Stanford, MIT, Berkeley, CMU, and more.

Instead of manually refreshing arXiv every morning, you set up a one-liner
cron job and let PaperPulse deliver a curated digest — no noise, no duplicates,
with the exact organization and abstract context that triggered each match.

**What makes it different from a plain arXiv RSS feed?**

- **Organization-aware** — filters by *who wrote it*, not just what category
  it's in. Tracks 10+ organizations out of the box; add your own in 30 seconds.
- **Authorship context detection** — rejects false positives like
  *"we evaluate on DeepMind Control Suite"* or *"extending OpenAI's Whisper"*
  using a two-stage match: keyword hit + authorship signal near the match.
- **Deduplication across runs** — SQLite tracks every paper ever seen; the
  second run after adding a new org won't re-notify you about old papers.
- **Inspection mode** — `--inspect` shows *exactly* which alias triggered
  each match and a 120-char context snippet, so you can tune filters with
  confidence.
- **Zero mandatory dependencies** — only `requests` and `pyyaml`; everything
  else is Python stdlib.

---

## Quick Start

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate

pip install -r requirements.txt

# sanity check — fetch and filter without writing anything
python main.py --dry-run

# full run (saves to SQLite, prints to console)
python main.py

# validate precision/recall interactively
python main.py --inspect --lookback 168 --sample 10
```

**Cron (Linux/macOS):**

```
5 * * * * cd /opt/wherepaper && ./venv/bin/python main.py >> logs/cron.log 2>&1
```

---

## CLI Reference

| Command | Description |
|---------|-------------|
| `python main.py` | Full pipeline: fetch → filter → dedup → notify → save |
| `--dry-run` | Fetch and filter but skip save/notify |
| `--inspect` | Show match context + false-negative sample for validation |
| `--lookback HOURS` | Override lookback window (default: from config) |
| `--sample N` | How many non-matched papers to sample in `--inspect` mode |
| `--stats` | Print database statistics and exit |
| `--recent DAYS` | List papers fetched in the last N days |
| `--purge DAYS` | Delete database entries older than N days |

---

## Architecture

```
PaperPulse/
├── config/config.yaml         ← all tunable parameters
├── src/
│   ├── sources/
│   │   ├── arxiv.py           ← arXiv Atom API fetcher
│   │   └── semantic_scholar.py ← S2 affiliation enrichment (optional)
│   ├── filter.py              ← two-stage org matching
│   ├── storage.py             ← SQLite deduplication
│   └── notifier.py            ← console + email output
├── tests/
│   ├── test_filter.py         ← 24 unit tests
│   ├── test_storage.py        ← 6 unit tests
│   └── test_arxiv_parser.py   ← 10 unit tests
└── main.py                    ← CLI entrypoint
```

**Data flow:**

```
arXiv API  ──►  fetch_all_categories()
                        │
                        ▼
               OrgFilter.filter_papers()
               [stage 1: org name match]
               [stage 2: authorship context]
                        │
                        ▼
               PaperStore.filter_new()   ← SQLite dedup
                        │
                        ▼
               Notifier.notify()
                        │
                        ▼
               PaperStore.save_papers()
```

---

## Design Journey: Problems and Solutions

This section documents what we tried, what broke, and why the current design
looks the way it does. It doubles as the project roadmap because each
"lesson learned" points toward a concrete next step.

---

### Problem 1 — RSS vs API: missing affiliation data

**Initial plan:** Use arXiv RSS feeds (`export.arxiv.org/rss/cs.AI`).

**What went wrong:** RSS entries contain title, abstract, and author *names*
but no affiliation data. There is no RSS field for "which institution the
authors are from". The plan was to filter by affiliation, so RSS is
fundamentally inadequate.

**Solution:** Switch to the **arXiv Atom XML API**
(`export.arxiv.org/api/query`). The response is richer and is the canonical
API. We parse it with `xml.etree.ElementTree` (stdlib, no extra dependency).

**Lesson:** The API and RSS use the same underlying data, but RSS is a lossy
projection. Always use the API for structured extraction.

---

### Problem 2 — Old-style arXiv IDs silently broken

**Bug found during testing:** The function `_extract_arxiv_id()` handled
modern IDs like `2401.12345v2` correctly (strip version → `2401.12345`), but
failed on legacy IDs like `http://arxiv.org/abs/hep-ph/9901001v1`.

The original implementation split on `/` and took the *last* segment:
```python
raw = url.rstrip("/").split("/")[-1]   # gives "9901001v1" — WRONG
```

The correct result is `hep-ph/9901001` (category prefix must be preserved).

**Fix:** Strip the known URL prefix first, then apply a regex to remove the
trailing version suffix:
```python
url = re.sub(r"v\d+$", "", url)        # version stripped cleanly
```

A unit test (`test_extract_arxiv_id_old_format`) now covers this.

---

### Problem 3 — Ambiguous short aliases causing massive false positives

**Discovery:** Running `--inspect --lookback 168` over 700 papers revealed
13 matched papers. Manual review showed all 13 were false positives:

| Alias | False positive trigger |
|-------|----------------------|
| `FAIR` | "FAIR principles" (open-science acronym: Findable/Accessible/Interoperable/Reusable) |
| `FAIR` | "FairFS" (algorithm name with "Fair" prefix) |
| `fair` | "fairness constraints", "fairer evaluation", "fair and accurate" |
| `CMU`  | "CMU-MOSI", "CMU-MOSEI" (dataset names from Carnegie Mellon) |
| `CMU`  | GitHub URL `cxcscmu` (substring match inside longer token) |
| `MSR`  | Various abbreviations unrelated to Microsoft Research |
| `SAIL` | Stanford AI Lab acronym — too short, many false matches |

**Root cause:** Case-insensitive substring matching on short tokens is too
aggressive. A 3-4 character string appears inside countless words and compound
tokens.

**Solution (two parts):**

1. **Remove the most ambiguous short aliases from `config.yaml`:**
   `FAIR`, `CMU`, `MSR`, `SAIL` are gone. Only kept unambiguous full names.

2. **Word-boundary enforcement for short aliases** (≤ 6 chars) in `filter.py`:
   ```python
   if len(alias) <= 6:
       escaped = r"\b" + escaped + r"\b"
   ```
   This prevents `CMU` from matching inside `cxcscmu`, but still allows
   `FAIR` (when used) to match as a standalone word.

**Result:** 13 false positives → 4.

---

### Problem 4 — Citation mentions vs. author affiliation

**What remained after fix #3:** 4 papers still matched, all false positives:

| Paper | Trigger | Why it's wrong |
|-------|---------|----------------|
| "Advantage-based Temporal Attack in RL" | `DeepMind` | "DeepMind Control Suite" is a benchmark name |
| "Whisper: Courtside Edition" | `OpenAI` | "OpenAI's Whisper" — citing someone else's model |
| "Meta-Learning … towards DeepMind's Adaptive Agent" | `DeepMind` | Survey about DeepMind's work, not authored by DeepMind |
| "From Labor to Collaboration" | `Anthropic` | "from the Anthropic Economic Index" — using their dataset |

**Root cause:** Text matching cannot distinguish between:
- *"We at OpenAI present GPT-5"* (authored by org)
- *"We extend OpenAI's Whisper"* (citing org's work)

This is the fundamental limitation of abstract text matching.

**Solution: two-stage matching with authorship context detection**

Added `_has_authorship_context()` in `filter.py`. For every org name hit, we
look at a 50-character window around it and require at least one *authorship
signal word*:

```python
_AUTHORSHIP_SIGNALS = re.compile(r"""
    \b(
        # Nouns after org: "OpenAI researchers", "DeepMind team"
        researchers? | team | authors? | scientists? | engineers? | lab | labs |
        collaboration | collaborators? |

        # Verbs where org is actor: "DeepMind presents", "Meta AI introduces"
        presents? | proposes? | introduces? | demonstrates? | releases? |
        develops? | designs? | trains? | investigates? | studies | shows? |

        # Prepositions indicating source: "from OpenAI", "at DeepMind", "by Google"
        # Note: "on" excluded — "on DeepMind Control Suite" is a citation
        from | at | by | between
    )\b
""", re.IGNORECASE | re.VERBOSE)
```

Additionally, a possessive-citation guard rejects `"OpenAI's [CapitalisedWord]"`:
```python
_CITATION_POSSESSIVE = re.compile(r"'s\s+[A-Z]")
```

**Edge case: Semantic Scholar affiliation data bypasses this check.**
When S2 returns structured affiliations, those strings come from a verified
database — no authorship context inference needed. The abstract length is
tracked separately so the check only applies to abstract text.

**Result:** 4 false positives → 1 (93% improvement over original 13).

---

### Problem 5 — Authorship window too wide catches "We evaluate on DeepMind …"

**New test case:** `"We evaluate our RL agent on DeepMind Control Suite."`

With an 80-char window, `we` at the start of the sentence was inside the
window of `DeepMind` at the end, triggering a false authorship signal.

**Root cause:** `we`/`our` as signals are too weak — they appear at the
start of almost every sentence in every paper, regardless of whether the org
is the author.

**Fix:** Remove `we`/`our` as standalone authorship signals. They were
originally included for patterns like "we at OpenAI", but that pattern is
already covered by `from | at | by` around the org name. Also reduced window
from 80 → 50 characters to limit cross-sentence interference.

Verified: `"We evaluate ... on DeepMind Control Suite"` now correctly
rejected. `"from OpenAI, we present"` still matches via `from`.

---

### Problem 6 — `max_results` truncates 7-day validation windows

**Discovered during validation:** Running `--inspect --lookback 168` (7 days)
fetched only 700 unique papers across 5 categories, all hitting the 200/category
ceiling. The arXiv API reported 164,162 total cs.AI papers; with 200 max, we
only saw ~3 days of cs.AI papers, not 7.

**Impact on normal operation:** For the production 30-hour cron window, this
is not a problem — 200 results per category comfortably covers 1–2 days of
submissions per category. The truncation only hurts multi-day validation runs.

**Workaround:** For validation, increase `max_results_per_category` in config
or use `--lookback 30` (the production window) for representative testing.

---

### Problem 7 — Recall ceiling: orgs not mentioned in abstract

**Fundamental observation:** After all precision improvements, a 30-hour
production window returned 0 matches on a quiet weekday. Diagnostic confirmed:
in the sampled papers, no org names appeared in the abstracts at all — not
even as false positives.

**This is not a bug — it is an architectural limitation.**

Many papers from top organizations do not name their institution in the
abstract. Common patterns:
- Short abstracts that go straight to technical content
- Multi-institutional papers that list affiliations only in the author block
- Papers that use only the lab's internal project name (not the company name)

**Estimated recall with abstract-only matching: ~65–75%**

For papers that do mention their org explicitly in the abstract with authorship
context, the current filter catches them reliably. The remaining 25–35% requires
a different data source.

---

## Roadmap

### Near-term: Semantic Scholar enrichment (highest ROI)

The S2 Graph API provides structured author affiliations. Given an arXiv ID:

```
GET https://api.semanticscholar.org/graph/v1/paper/arXiv:2401.12345
    ?fields=authors,authors.affiliations
```

This closes most of the recall gap because S2 indexes affiliation metadata
from paper PDFs, not just abstracts.

**Current state:** `src/sources/semantic_scholar.py` is fully implemented.
Enable in `config.yaml`:
```yaml
semantic_scholar:
  enabled: true
  api_key: "your_key_here"    # free key at semanticscholar.org/product/api
  enrich_on_match: false       # true = enrich every paper (slower, better recall)
```

**Limitation:** Very recent papers (< 3–5 days) often have no S2 affiliation
data yet. S2 indexing lag is the main remaining recall issue.

**Free tier rate limits:**
- Without API key: ~100 req / 5 min (enough for small runs)
- With free API key: 1 req / sec (sufficient for daily cron with ~100 papers)

---

### Medium-term: Multiple match strategies with confidence scoring

Currently matching is binary (match / no match). A confidence score would
allow a softer threshold and per-org tuning:

| Signal | Confidence |
|--------|-----------|
| Org name + authorship verb in abstract | 0.85 |
| Org name + preposition in abstract | 0.75 |
| S2 structured affiliation | 1.00 |
| Org name in abstract (no authorship signal) | 0.40 |

Papers above a configurable threshold get notified; borderline papers get
flagged for manual review.

---

### Medium-term: Additional paper sources

The arXiv API covers the vast majority of ML/AI research. Two notable gaps:

**OpenAI blog / research page:** OpenAI sometimes publishes technical reports
directly to `openai.com/research` without an arXiv preprint, or posts there
weeks before the arXiv version. The page is rendered with client-side
JavaScript, so scraping requires Playwright/Selenium. Complexity is high;
recommend waiting for the Rust rewrite.

**Papers With Code:** `paperswithcode.com/api/v1/papers` has ML paper
metadata including links to implementations. Not primarily useful for
affiliation filtering but could add GitHub repository links to notifications.

---

### Long-term: Rust rewrite

The Python MVP was designed with a clean module boundary at each stage
(fetch → filter → store → notify) specifically to make a Rust rewrite
tractable. Key architectural notes for the rewrite:

- `Paper` struct maps directly to a Rust struct with `serde` derive
- SQLite via `rusqlite` crate (same schema)
- arXiv Atom parsing via `quick-xml` (streaming, low memory)
- Async HTTP via `reqwest` (can fetch all 5 categories concurrently — 5× speed)
- Config via `serde_yaml` + a typed config struct (catches YAML errors at startup)
- Error types: `FetchError | ParseError | FilterError | StorageError | NotifyError`
  map cleanly to Rust enums

The Python MVP will remain in production until the Rust version passes the
same test coverage. No big-bang rewrite.

---

## Configuration Reference

```yaml
arxiv_categories:
  - cs.AI            # Artificial Intelligence
  - cs.LG            # Machine Learning
  - cs.CL            # Computation and Language
  - cs.CV            # Computer Vision
  - stat.ML          # Statistics - Machine Learning

fetch:
  lookback_hours: 30             # match your cron interval + small buffer
  max_results_per_category: 200  # 200 is enough for 30h; raise for longer windows
  request_delay_seconds: 3       # arXiv asks for ≥ 3s between requests

organizations:
  OpenAI:
    - "OpenAI"
  Google DeepMind:
    - "Google DeepMind"
    - "DeepMind"
    - "Google Research"
    - "Google Brain"
  # ... (see config/config.yaml for full list)

semantic_scholar:
  enabled: false
  api_key: ""
  enrich_on_match: false

notification:
  type: console                  # console | email | both
  min_papers_to_notify: 1
  email:
    smtp_server: smtp.gmail.com
    port: 587
    sender: you@gmail.com
    password: "app-specific-password"
    recipient: you@gmail.com

database:
  path: data/papers.db

logging:
  level: INFO
  file: logs/wherepaper.log
  max_bytes: 10485760            # 10 MB
  backup_count: 5
```

**Alias design rules** (learned from false-positive analysis):

- Aliases ≤ 6 characters automatically get `\b` word boundaries
- Avoid plain English words (`fair`, `open`) as aliases — too ambiguous
- Avoid acronyms that double as dataset prefixes (`CMU`, `FAIR`, `SAIL`)
- Prefer full institution names; short forms only when unambiguous

---

## Testing

```bash
python tests/test_filter.py       # 24 tests — org matching, authorship context
python tests/test_storage.py      # 6 tests  — SQLite CRUD, dedup, purge
python tests/test_arxiv_parser.py # 10 tests — XML parsing, date handling, ID normalization
```

All 40 tests run without network access.

---

## Known Limitations

| Limitation | Impact | Mitigation |
|-----------|--------|-----------|
| Abstract text matching ≠ authorship | ~25–35% miss rate | Enable S2 enrichment |
| S2 indexing lag (3–5 days) | Very recent papers not found | Accept; run daily |
| `max_results=200` truncates long windows | 7-day `--inspect` understates coverage | Use 30h window for production |
| `"from the Anthropic X"` dataset pattern | 1 known false positive type | Track as P1 bug |
| OpenAI/DeepMind web pages not scraped | Papers published without arXiv preprint missed | Playwright integration (future) |

---

## Dependencies

```
requests>=2.31.0    # HTTP
pyyaml>=6.0         # config parsing
```

Python 3.9+ required. No other runtime dependencies.
`xml.etree.ElementTree` and `sqlite3` are stdlib.
