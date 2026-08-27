from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from .config import ZoteroConfig
from .http import RetryClient
from .models import Paper

LOGGER = logging.getLogger("zotero_radar.zotero")


class ZoteroClient:
    API_ROOT = "https://api.zotero.org"

    def __init__(self, config: ZoteroConfig, http: RetryClient | None = None) -> None:
        self.config = config
        self.http = http or RetryClient(headers={"Zotero-API-Key": config.api_key})
        plural = "users" if config.library_type == "user" else "groups"
        self.base_url = f"{self.API_ROOT}/{plural}/{config.library_id}"
        self.last_stats: dict[str, Any] = {}

    def fetch_library(self) -> list[Paper]:
        collection_membership = self._collection_membership()
        items = self._fetch_all(f"{self.base_url}/items/top")
        papers: list[Paper] = []
        allowed_types = set(self.config.item_types)
        excluded_types: dict[str, int] = {}
        excluded_collections = 0
        missing_titles = 0
        for item in items:
            data = item.get("data", {})
            if data.get("itemType") not in allowed_types:
                item_type = data.get("itemType") or "unknown"
                excluded_types[item_type] = excluded_types.get(item_type, 0) + 1
                continue
            item_collections = set(data.get("collections", []))
            if self.config.include_collections and not item_collections.intersection(
                collection_membership["include"]
            ):
                excluded_collections += 1
                continue
            if self.config.exclude_collections and item_collections.intersection(
                collection_membership["exclude"]
            ):
                excluded_collections += 1
                continue
            paper = self._to_paper(item)
            if paper.title:
                papers.append(paper)
            else:
                missing_titles += 1
        self.last_stats = {
            "top_level_items": len(items),
            "eligible_items": len(papers),
            "excluded_by_type": sum(excluded_types.values()),
            "excluded_type_breakdown": dict(sorted(excluded_types.items())),
            "excluded_by_collection": excluded_collections,
            "excluded_missing_title": missing_titles,
        }
        LOGGER.info(
            "Zotero 筛选结果：顶层记录 %d 条；用于画像 %d 篇；类型排除 %d；收藏夹排除 %d；缺标题 %d",
            len(items),
            len(papers),
            self.last_stats["excluded_by_type"],
            excluded_collections,
            missing_titles,
        )
        return papers

    def _fetch_all(self, url: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        start = 0
        base_params = dict(params or {})
        while True:
            page_params = {**base_params, "limit": 100, "start": start, "format": "json"}
            page = self.http.request_json("GET", url, params=page_params)
            if not isinstance(page, list):
                raise TypeError("Zotero API 返回了非列表数据")
            output.extend(page)
            LOGGER.info("Zotero 分页进度：本页 %d 条，累计 %d 条", len(page), len(output))
            if len(page) < 100:
                break
            start += len(page)
        return output

    def _collection_membership(self) -> dict[str, set[str]]:
        include_requested = set(self.config.include_collections)
        exclude_requested = set(self.config.exclude_collections)
        if not include_requested and not exclude_requested:
            return {"include": set(), "exclude": set()}

        collections = self._fetch_all(f"{self.base_url}/collections")
        parent_by_key = {
            item.get("key", ""): item.get("data", {}).get("parentCollection") or ""
            for item in collections
        }

        def descendants(keys: Iterable[str]) -> set[str]:
            expanded = set(keys)
            changed = True
            while changed:
                changed = False
                for key, parent in parent_by_key.items():
                    if parent in expanded and key not in expanded:
                        expanded.add(key)
                        changed = True
            return expanded

        return {
            "include": descendants(include_requested),
            "exclude": descendants(exclude_requested),
        }

    @staticmethod
    def _to_paper(item: dict[str, Any]) -> Paper:
        data = item.get("data", {})
        authors: list[str] = []
        for creator in data.get("creators", []):
            if creator.get("name"):
                authors.append(creator["name"])
            else:
                full = " ".join(
                    part for part in [creator.get("firstName", ""), creator.get("lastName", "")] if part
                )
                if full:
                    authors.append(full)
        issn_value = data.get("ISSN", "")
        issns = [part.strip() for part in issn_value.replace(",", ";").split(";") if part.strip()]
        doi = data.get("DOI", "")
        url = data.get("url", "") or (f"https://doi.org/{doi}" if doi else "")
        return Paper(
            id=f"zotero:{item.get('key', data.get('key', ''))}",
            title=data.get("title", ""),
            abstract=data.get("abstractNote", ""),
            authors=authors,
            journal=data.get("publicationTitle", "") or data.get("conferenceName", ""),
            issn=issns,
            published_at=data.get("date", ""),
            added_at=data.get("dateAdded", ""),
            doi=doi,
            url=url,
            source="zotero",
            source_id=item.get("key", ""),
            item_type=data.get("itemType", ""),
            tags=[tag.get("tag", "") for tag in data.get("tags", []) if tag.get("tag")],
            extra={"version": item.get("version")},
        )
