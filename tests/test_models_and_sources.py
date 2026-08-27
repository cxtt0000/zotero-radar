from datetime import UTC, datetime

from zotero_radar.config import JournalConfig, SourcesConfig
from zotero_radar.fetcher import attach_journal_quality, merge_papers
from zotero_radar.models import Paper
from zotero_radar.sources.crossref import CrossrefSource
from zotero_radar.sources.openalex import OpenAlexSource


class RecordingHTTP:
    def __init__(self):
        self.params = None

    def request_json(self, method, url, *, params=None, **kwargs):
        self.params = params
        return {"message": {"items": []}}


def test_doi_fingerprint_is_stable():
    a = Paper(id="1", title="Title A", doi="https://doi.org/10.1/ABC")
    b = Paper(id="2", title="Different", doi="doi:10.1/abc")
    assert a.fingerprint == b.fingerprint == "doi:10.1/abc"


def test_non_latin_titles_do_not_collapse_to_one_fingerprint():
    first = Paper(id="1", title="医学影像基础模型")
    second = Paper(id="2", title="临床多模态推理")
    assert first.fingerprint != second.fingerprint


def test_merge_uses_longer_abstract_and_combines_sources():
    first = Paper(id="1", title="Same", doi="10.1/test", abstract="short", source="crossref")
    second = Paper(
        id="2",
        title="Same",
        doi="10.1/test",
        abstract="a much longer abstract",
        source="openalex",
        tags=["topic"],
        extra={"journal_quality": 0.9},
    )
    first.extra["journal_quality"] = 0.7
    merged = merge_papers(first, second)
    assert merged.abstract == "a much longer abstract"
    assert merged.extra["merged_sources"] == ["crossref", "openalex"]
    assert merged.tags == ["topic"]
    assert merged.extra["journal_quality"] == 0.9


def test_crossref_mapping_strips_markup():
    paper = CrossrefSource._map_item(
        {
            "DOI": "10.1/example",
            "title": ["A paper"],
            "abstract": "<jats:p>An &amp; abstract.</jats:p>",
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "container-title": ["Test Journal"],
            "ISSN": ["1234-5678"],
            "published": {"date-parts": [[2026, 8, 26]]},
            "URL": "https://doi.org/10.1/example",
        },
        JournalConfig(name="Test Journal", issn="1234-5678"),
    )
    assert paper is not None
    assert paper.abstract == "An & abstract."
    assert paper.authors == ["Ada Lovelace"]
    assert paper.published_at == "2026-08-26"


def test_crossref_fetch_uses_publication_window_not_reindex_window():
    http = RecordingHTTP()
    source = CrossrefSource(SourcesConfig(), http=http)
    source.fetch(
        JournalConfig(name="Test Journal", issn="1234-5678"),
        datetime(2026, 8, 23, tzinfo=UTC),
        datetime(2026, 8, 26, tzinfo=UTC),
    )
    assert "from-pub-date:2026-08-23" in http.params["filter"]
    assert "until-pub-date:2026-08-26" in http.params["filter"]
    assert "index-date" not in http.params["filter"]
    assert http.params["sort"] == "published"


def test_openalex_abstract_reconstruction():
    inverted = {"world": [1], "hello": [0], "again": [2]}
    assert OpenAlexSource._abstract(inverted) == "hello world again"


def test_archived_papers_receive_configured_journal_quality():
    paper = Paper(id="1", title="Paper", journal="Test Journal", issn=["1234-5678"])
    attach_journal_quality(
        [paper],
        [JournalConfig(name="Test Journal", issn="1234-5678", quality_score=0.91)],
    )
    assert paper.extra["journal_quality"] == 0.91
