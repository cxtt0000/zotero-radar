from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from urllib.parse import quote

from ..config import JournalConfig, SourcesConfig
from ..http import RetryClient
from ..models import Paper
from ..utils import strip_markup
from .base import LiteratureSource

LOGGER = logging.getLogger("zotero_radar.sources.crossref")


class CrossrefSource(LiteratureSource):
    name = "crossref"
    API_ROOT = "https://api.crossref.org"

    def __init__(self, config: SourcesConfig, http: RetryClient | None = None) -> None:
        super().__init__(config)
        user_agent = "ZoteroRadar/0.1"
        if config.request_email:
            user_agent += f" (mailto:{config.request_email})"
        self.http = http or RetryClient(headers={"User-Agent": user_agent})

    def fetch(self, journal: JournalConfig, since: datetime, until: datetime) -> list[Paper]:
        if not journal.issn:
            LOGGER.warning("Crossref：%s 缺少 ISSN，跳过", journal.name)
            return []
        url = f"{self.API_ROOT}/journals/{quote(journal.issn, safe='')}/works"
        params: dict[str, Any] = {
            "filter": (
                f"from-pub-date:{since.date().isoformat()},"
                f"until-pub-date:{until.date().isoformat()},type:journal-article"
            ),
            "rows": min(self.config.per_journal_limit, 1000),
            "sort": "published",
            "order": "desc",
            "select": (
                "DOI,title,abstract,author,container-title,ISSN,published-online,"
                "published-print,published,URL,type,indexed,subject"
            ),
        }
        if self.config.request_email:
            params["mailto"] = self.config.request_email
        payload = self.http.request_json("GET", url, params=params)
        items = payload.get("message", {}).get("items", [])
        return [paper for item in items if (paper := self._map_item(item, journal)) is not None]

    @classmethod
    def _map_item(cls, item: dict[str, Any], journal: JournalConfig) -> Paper | None:
        title_values = item.get("title") or []
        title = title_values[0] if title_values else ""
        if not title:
            return None
        authors = []
        for author in item.get("author") or []:
            name = " ".join(part for part in [author.get("given", ""), author.get("family", "")] if part)
            if name:
                authors.append(name)
        containers = item.get("container-title") or []
        published = cls._date_parts(
            item.get("published-online") or item.get("published-print") or item.get("published")
        )
        doi = item.get("DOI", "")
        return Paper(
            id=f"crossref:{doi or item.get('URL', title)}",
            title=title,
            abstract=strip_markup(item.get("abstract", "")),
            authors=authors,
            journal=containers[0] if containers else journal.name,
            issn=item.get("ISSN") or ([journal.issn] if journal.issn else []),
            published_at=published,
            doi=doi,
            url=item.get("URL", ""),
            source="crossref",
            source_id=doi,
            tags=item.get("subject") or [],
            extra={"indexed_at": (item.get("indexed") or {}).get("date-time", "")},
        )

    @staticmethod
    def _date_parts(value: dict[str, Any] | None) -> str:
        parts = (value or {}).get("date-parts") or []
        if not parts:
            return ""
        values = list(parts[0])
        while len(values) < 3:
            values.append(1)
        try:
            return f"{int(values[0]):04d}-{int(values[1]):02d}-{int(values[2]):02d}"
        except (TypeError, ValueError):
            return ""
