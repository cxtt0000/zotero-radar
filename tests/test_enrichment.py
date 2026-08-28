from zotero_radar.config import SourcesConfig
from zotero_radar.enrichment import enrich_missing_abstracts, extract_abstract_from_html
from zotero_radar.models import Paper


class FakeSemanticScholar:
    def __init__(self):
        self.calls = 0

    def request_json(self, method, url, *, json_body=None, **kwargs):
        self.calls += 1
        assert method == "POST"
        assert json_body == {"ids": ["DOI:10.1/one", "DOI:10.1/two"]}
        return [
            {
                "title": "Relevant first paper",
                "abstract": "A sufficiently detailed abstract from Semantic Scholar. " * 3,
                "externalIds": {"DOI": "10.1/one"},
            },
            None,
        ]


class FakePublisher:
    def __init__(self):
        self.calls = 0

    def request_text(self, method, url, **kwargs):
        self.calls += 1
        return """
        <html><body><h2>Abstract</h2><p>
        This publisher abstract contains enough scientific detail to be accepted by the parser,
        including methods, mechanisms, and the principal result of the study.
        </p><h2>References</h2></body></html>
        """


class FailingClient:
    def request_json(self, *args, **kwargs):
        raise AssertionError("positive cache should avoid Semantic Scholar")

    def request_text(self, *args, **kwargs):
        raise AssertionError("positive cache should avoid publisher pages")


def test_enrichment_batches_dois_uses_publisher_fallback_and_reuses_sqlite(tmp_path):
    papers = [
        Paper(id="1", title="Relevant first paper", doi="10.1/one"),
        Paper(id="2", title="Relevant second paper", doi="10.1/two"),
    ]
    semantic = FakeSemanticScholar()
    publisher = FakePublisher()
    config = SourcesConfig(publisher_workers=1)

    stats = enrich_missing_abstracts(
        papers,
        config,
        tmp_path,
        semantic_client=semantic,
        publisher_client=publisher,
    )
    assert stats.semantic_scholar == 1
    assert stats.publisher == 1
    assert stats.remaining_missing == 0
    assert semantic.calls == 1
    assert publisher.calls == 1
    assert (tmp_path / "metadata_cache.sqlite3").exists()

    cached_papers = [
        Paper(id="1", title="Relevant first paper", doi="10.1/one"),
        Paper(id="2", title="Relevant second paper", doi="10.1/two"),
    ]
    cached = enrich_missing_abstracts(
        cached_papers,
        config,
        tmp_path,
        semantic_client=FailingClient(),
        publisher_client=FailingClient(),
    )
    assert cached.cache_hits == 2
    assert cached.remaining_missing == 0


def test_extract_abstract_prefers_structured_metadata_and_aps_section():
    structured = extract_abstract_from_html(
        '<meta name="citation_abstract" content="' + "Structured abstract text. " * 5 + '">'
    )
    assert structured.startswith("Structured abstract")

    aps = extract_abstract_from_html(
        "<h2>Abstract</h2><p>" + "APS article abstract with scientific content. " * 4 + "</p>"
        "<h2>Export citation</h2><p>This must not be included.</p>"
    )
    assert aps.startswith("APS article abstract")
    assert "must not be included" not in aps
