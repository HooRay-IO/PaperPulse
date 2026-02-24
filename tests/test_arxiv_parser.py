"""Unit tests for arXiv Atom XML parsing."""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from datetime import timezone
from src.sources.arxiv import _parse_feed, _extract_arxiv_id

# Minimal valid Atom feed with one entry
SAMPLE_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns:dc="http://purl.org/dc/elements/1.1/"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <title>ArXiv Query</title>
  <opensearch:totalResults>1</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2401.12345v2</id>
    <published>2026-02-23T18:00:00Z</published>
    <updated>2026-02-24T10:00:00Z</updated>
    <title>
      Scaling Language Models: a Study from Google DeepMind
    </title>
    <summary>
      We introduce a new scaling law study conducted at Google DeepMind.
      Our experiments show that compute-optimal training outperforms naive scaling.
    </summary>
    <author>
      <name>Alice Smith</name>
    </author>
    <author>
      <name>Bob Jones</name>
    </author>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.AI" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
</feed>
"""

# Entry older than cutoff — should be filtered out
OLD_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns:dc="http://purl.org/dc/elements/1.1/"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <entry>
    <id>http://arxiv.org/abs/2301.00001v1</id>
    <published>2023-01-01T00:00:00Z</published>
    <updated>2023-01-01T00:00:00Z</updated>
    <title>Old Paper</title>
    <summary>Old abstract.</summary>
    <author><name>Old Author</name></author>
    <category term="cs.AI" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
</feed>
"""


def _far_future_cutoff():
    from datetime import datetime
    return datetime(2099, 1, 1, tzinfo=timezone.utc)

def _past_cutoff():
    from datetime import datetime
    return datetime(2020, 1, 1, tzinfo=timezone.utc)


def test_parse_basic_fields():
    papers = _parse_feed(SAMPLE_FEED, _past_cutoff(), "cs.AI")
    assert len(papers) == 1
    p = papers[0]
    assert p.arxiv_id == "2401.12345"   # version stripped
    assert "Google DeepMind" in p.abstract
    assert "Scaling Language Models" in p.title
    assert p.authors == ["Alice Smith", "Bob Jones"]
    assert "cs.CL" in p.categories
    assert "cs.AI" in p.categories
    assert p.url == "https://arxiv.org/abs/2401.12345"


def test_published_is_utc_aware():
    papers = _parse_feed(SAMPLE_FEED, _past_cutoff(), "cs.AI")
    p = papers[0]
    assert p.published.tzinfo is not None
    assert p.published.tzinfo == timezone.utc


def test_cutoff_filters_old_papers():
    # Use a cutoff in the future: the 2026 paper should not pass
    papers = _parse_feed(SAMPLE_FEED, _far_future_cutoff(), "cs.AI")
    assert len(papers) == 0


def test_old_entry_filtered():
    papers = _parse_feed(OLD_FEED, _past_cutoff(), "cs.AI")
    # 2023-01-01 is after 2020 cutoff so it passes
    # We actually want to test that with a recent cutoff it's filtered
    from datetime import datetime
    cutoff_2025 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    papers = _parse_feed(OLD_FEED, cutoff_2025, "cs.AI")
    assert len(papers) == 0


def test_extract_arxiv_id_with_version():
    assert _extract_arxiv_id("http://arxiv.org/abs/2401.12345v2") == "2401.12345"

def test_extract_arxiv_id_no_version():
    assert _extract_arxiv_id("http://arxiv.org/abs/2401.12345") == "2401.12345"

def test_extract_arxiv_id_bare():
    assert _extract_arxiv_id("2401.12345") == "2401.12345"

def test_extract_arxiv_id_old_format():
    # Old arXiv IDs: hep-ph/9901001v1
    result = _extract_arxiv_id("http://arxiv.org/abs/hep-ph/9901001v1")
    assert result == "hep-ph/9901001"

def test_title_whitespace_normalized():
    papers = _parse_feed(SAMPLE_FEED, _past_cutoff(), "cs.AI")
    # Title has leading/trailing newlines and extra spaces in source XML
    assert "\n" not in papers[0].title
    assert "  " not in papers[0].title


def test_malformed_xml_returns_empty():
    papers = _parse_feed("<not valid xml<<<", _past_cutoff(), "cs.AI")
    assert papers == []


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
