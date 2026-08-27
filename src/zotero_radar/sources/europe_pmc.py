from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from ..config import JournalConfig, SourcesConfig
from ..http import RetryClient
from ..models import Paper
from ..utils import strip_markup
from .base import LiteratureSource

LOGGER = logging.getLogger("zotero_radar.sources.europe_pmc")


class EuropePMCSource(LiteratureSource):
    name = "europe_pmc"
    API_ROOT = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    def __init__(self, config: SourcesConfig, http: RetryClient | None = None) -> None:
        super().__init__(config)
        self.http = http or RetryClient()

    def fetch(self, journal: JournalConfig, since: datetime, until: datetime) -> list[Paper]:
        journal_query = f'ISSN:"{journal.issn}"' if journal.issn else f'JOURNAL:"{journal.name}"'
        query = (
            f"{journal_query} AND FIRST_PDATE:[{since.date().isoformat()} TO "
            f"{until.date().isoformat()}]"
        )
        params: dict[str, Any] = {
            "query": query,
            "format": "json",
            "resultType": "core",
            "pageSize": min(self.config.per_journal_limit, 1000),
            "sort": "FIRST_PDATE_D desc",
        }
        payload = self.http.request_json("GET", self.API_ROOT, params=params)
        results = (payload.get("resultList") or {}).get("result") or []
        return [paper for item in results if (paper := self._map_item(item, journal)) is not None]

    @staticmethod
    def _map_item(item: dict[str, Any], journal: JournalConfig) -> Paper | None:
        title = item.get("title") or ""
        if not title:
            return None
        author_list = (item.get("authorList") or {}).get("author") or []
        authors = [author.get("fullName", "") for author in author_list if author.get("fullName")]
        journal_info = item.get("journalInfo") or {}
        journal_data = journal_info.get("journal") or {}
        doi = item.get("doi") or ""
        source_id = f"{item.get('source', '')}:{item.get('id', '')}"
        full_text_urls = (item.get("fullTextUrlList") or {}).get("fullTextUrl") or []
        url = next(
            (entry.get("url", "") for entry in full_text_urls if entry.get("url")),
            f"https://europepmc.org/article/{source_id.replace(':', '/')}",
        )
        return Paper(
            id=f"europe_pmc:{source_id}",
            title=title,
            abstract=strip_markup(item.get("abstractText", "")),
            authors=authors,
            journal=journal_data.get("title") or journal.name,
            issn=[value for value in [journal_data.get("issn"), journal.issn] if value],
            published_at=(
                journal_info.get("electronicPublicationDate")
                or journal_info.get("printPublicationDate")
                or item.get("firstPublicationDate")
                or ""
            ),
            doi=doi,
            url=url,
            source="europe_pmc",
            source_id=source_id,
            tags=item.get("keywordList", {}).get("keyword", []) if item.get("keywordList") else [],
            extra={"is_open_access": item.get("isOpenAccess") == "Y"},
        )

