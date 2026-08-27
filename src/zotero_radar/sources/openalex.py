from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from ..config import JournalConfig, SourcesConfig
from ..http import RetryClient
from ..models import Paper
from .base import LiteratureSource

LOGGER = logging.getLogger("zotero_radar.sources.openalex")


class OpenAlexSource(LiteratureSource):
    name = "openalex"
    API_ROOT = "https://api.openalex.org/works"

    def __init__(self, config: SourcesConfig, http: RetryClient | None = None) -> None:
        super().__init__(config)
        self.http = http or RetryClient()

    def fetch(self, journal: JournalConfig, since: datetime, until: datetime) -> list[Paper]:
        if not journal.issn:
            LOGGER.warning("OpenAlex：%s 缺少 ISSN，跳过", journal.name)
            return []
        filters = (
            f"primary_location.source.issn:{journal.issn},"
            f"from_publication_date:{since.date().isoformat()},"
            f"to_publication_date:{until.date().isoformat()},type:article"
        )
        output: list[Paper] = []
        cursor = "*"
        while len(output) < self.config.per_journal_limit:
            params: dict[str, Any] = {
                "filter": filters,
                "per_page": min(100, self.config.per_journal_limit - len(output)),
                "cursor": cursor,
                "sort": "publication_date:desc",
            }
            if self.config.request_email:
                params["mailto"] = self.config.request_email
            if self.config.openalex_api_key:
                params["api_key"] = self.config.openalex_api_key
            payload = self.http.request_json("GET", self.API_ROOT, params=params)
            results = payload.get("results") or []
            output.extend(
                paper for item in results if (paper := self._map_item(item, journal)) is not None
            )
            next_cursor = (payload.get("meta") or {}).get("next_cursor")
            if not results or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return output[: self.config.per_journal_limit]

    @classmethod
    def _map_item(cls, item: dict[str, Any], journal: JournalConfig) -> Paper | None:
        title = item.get("title") or item.get("display_name") or ""
        if not title:
            return None
        location = item.get("primary_location") or {}
        source = location.get("source") or {}
        ids = item.get("ids") or {}
        doi = (ids.get("doi") or item.get("doi") or "").removeprefix("https://doi.org/")
        url = location.get("landing_page_url") or ids.get("doi") or item.get("id", "")
        authors = [
            (authorship.get("author") or {}).get("display_name", "")
            for authorship in item.get("authorships") or []
        ]
        concepts = [
            topic.get("display_name", "")
            for topic in (item.get("topics") or [])[:5]
            if topic.get("display_name")
        ]
        return Paper(
            id=f"openalex:{item.get('id', doi or title)}",
            title=title,
            abstract=cls._abstract(item.get("abstract_inverted_index")),
            authors=authors,
            journal=source.get("display_name") or journal.name,
            issn=source.get("issn") or ([journal.issn] if journal.issn else []),
            published_at=item.get("publication_date") or "",
            doi=doi,
            url=url,
            source="openalex",
            source_id=item.get("id", ""),
            tags=concepts,
            extra={
                "open_access": item.get("open_access") or {},
                "cited_by_count": item.get("cited_by_count", 0),
            },
        )

    @staticmethod
    def _abstract(inverted: dict[str, list[int]] | None) -> str:
        if not inverted:
            return ""
        positioned = [(position, word) for word, positions in inverted.items() for position in positions]
        return " ".join(word for _, word in sorted(positioned))

