from __future__ import annotations

import logging
from datetime import datetime

from .config import JournalConfig, SourcesConfig
from .models import Paper
from .sources import CrossrefSource, EuropePMCSource, LiteratureSource, OpenAlexSource

LOGGER = logging.getLogger("zotero_radar.fetcher")


SOURCE_TYPES: dict[str, type[LiteratureSource]] = {
    "crossref": CrossrefSource,
    "openalex": OpenAlexSource,
    "europe_pmc": EuropePMCSource,
}


def fetch_all(config: SourcesConfig, since: datetime, until: datetime) -> tuple[list[Paper], list[str]]:
    merged: dict[str, Paper] = {}
    errors: list[str] = []
    enabled_journals = [journal for journal in config.journals if journal.enabled]
    for journal in enabled_journals:
        providers = journal.providers or config.providers
        for provider_name in providers:
            source_type = SOURCE_TYPES.get(provider_name)
            if source_type is None:
                errors.append(f"未知文献源：{provider_name}")
                continue
            try:
                papers = source_type(config).fetch(journal, since, until)
                LOGGER.info("抓取：%s / %s 返回 %d 篇", journal.name, provider_name, len(papers))
            except Exception as error:  # one source must not abort all journals
                message = f"{journal.name} / {provider_name}: {error}"
                LOGGER.exception("文献源失败：%s", message)
                errors.append(message)
                continue
            for paper in papers:
                paper.extra["journal_quality"] = max(
                    float(paper.extra.get("journal_quality", 0.0)), journal.quality_score
                )
                existing = merged.get(paper.fingerprint)
                merged[paper.fingerprint] = merge_papers(existing, paper) if existing else paper
    output = sorted(merged.values(), key=lambda paper: paper.published_at or "", reverse=True)
    LOGGER.info("抓取完成：跨来源去重后 %d 篇", len(output))
    return output, errors


def merge_papers(primary: Paper, incoming: Paper) -> Paper:
    if len(incoming.abstract) > len(primary.abstract):
        primary.abstract = incoming.abstract
    if not primary.doi and incoming.doi:
        primary.doi = incoming.doi
    if not primary.url and incoming.url:
        primary.url = incoming.url
    if len(incoming.authors) > len(primary.authors):
        primary.authors = incoming.authors
    primary.issn = list(dict.fromkeys(primary.issn + incoming.issn))
    primary.tags = list(dict.fromkeys(primary.tags + incoming.tags))
    sources = set(primary.extra.get("merged_sources", [primary.source]))
    sources.add(incoming.source)
    primary.extra["merged_sources"] = sorted(sources)
    primary.extra.setdefault("source_records", {})[incoming.source] = incoming.source_id
    primary.extra["journal_quality"] = max(
        float(primary.extra.get("journal_quality", 0.0)),
        float(incoming.extra.get("journal_quality", 0.0)),
    )
    return primary


def attach_journal_quality(papers: list[Paper], journals: list[JournalConfig]) -> None:
    """Attach configured journal priors when screening an archived or imported paper list."""
    by_name = {journal.name.casefold(): journal.quality_score for journal in journals}
    by_issn = {
        journal.issn.upper(): journal.quality_score for journal in journals if journal.issn
    }
    for paper in papers:
        matches = [by_name.get(paper.journal.casefold())]
        matches.extend(by_issn.get(issn.upper()) for issn in paper.issn)
        configured = [float(score) for score in matches if score is not None]
        current = float(paper.extra.get("journal_quality", 0.5))
        paper.extra["journal_quality"] = max([current, *configured])
