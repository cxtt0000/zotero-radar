from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .config import SourcesConfig
from .http import RetryClient
from .models import Paper
from .utils import iso_z, parse_datetime, utc_now

LOGGER = logging.getLogger("zotero_radar.enrichment")
SEMANTIC_SCHOLAR_BATCH = "https://api.semanticscholar.org/graph/v1/paper/batch"


@dataclass(slots=True)
class EnrichmentStats:
    total: int
    initially_missing: int
    cache_hits: int = 0
    negative_cache_hits: int = 0
    semantic_scholar: int = 0
    publisher: int = 0
    remaining_missing: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AbstractCache:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS abstract_cache (
                fingerprint TEXT PRIMARY KEY,
                doi TEXT NOT NULL,
                title TEXT NOT NULL,
                abstract TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )
            """
        )
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def get(self, paper: Paper, negative_days: int) -> tuple[str, str, bool] | None:
        row = self.connection.execute(
            "SELECT abstract, source, status, fetched_at FROM abstract_cache WHERE fingerprint = ?",
            (paper.fingerprint,),
        ).fetchone()
        if row is None:
            return None
        abstract, source, status, fetched_at = row
        if abstract:
            return str(abstract), str(source), False
        fetched = parse_datetime(str(fetched_at))
        fresh_negative = bool(
            status == "missing"
            and fetched is not None
            and fetched >= utc_now() - timedelta(days=negative_days)
        )
        return "", str(source), fresh_negative

    def put(self, paper: Paper, abstract: str, source: str) -> None:
        self.connection.execute(
            """
            INSERT INTO abstract_cache
                (fingerprint, doi, title, abstract, source, status, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(fingerprint) DO UPDATE SET
                doi=excluded.doi,
                title=excluded.title,
                abstract=excluded.abstract,
                source=excluded.source,
                status=excluded.status,
                fetched_at=excluded.fetched_at
            """,
            (
                paper.fingerprint,
                paper.doi,
                paper.title,
                abstract,
                source,
                "found" if abstract else "missing",
                iso_z(),
            ),
        )
        self.connection.commit()


def enrich_missing_abstracts(
    papers: list[Paper],
    config: SourcesConfig,
    storage_root: Path,
    *,
    semantic_client: RetryClient | None = None,
    publisher_client: RetryClient | None = None,
) -> EnrichmentStats:
    missing = [paper for paper in papers if not paper.abstract]
    stats = EnrichmentStats(total=len(papers), initially_missing=len(missing))
    if not config.enrich_missing_abstracts or not missing:
        stats.remaining_missing = len(missing)
        return stats

    cache = AbstractCache(storage_root / "metadata_cache.sqlite3")
    try:
        unresolved: list[Paper] = []
        negative_candidates: set[str] = set()
        for paper in missing:
            cached = cache.get(paper, config.abstract_negative_cache_days)
            if cached is None:
                unresolved.append(paper)
                continue
            abstract, source, fresh_negative = cached
            if abstract:
                _apply_abstract(paper, abstract, source)
                stats.cache_hits += 1
            elif fresh_negative:
                stats.negative_cache_hits += 1
            else:
                unresolved.append(paper)

        doi_papers = [paper for paper in unresolved if paper.doi]
        semantic_scholar_succeeded = False
        if doi_papers:
            try:
                filled = _semantic_scholar_fill(
                    doi_papers, config.semantic_scholar_api_key, semantic_client
                )
                for paper, abstract in filled:
                    _apply_abstract(paper, abstract, "semantic_scholar")
                    cache.put(paper, abstract, "semantic_scholar")
                    stats.semantic_scholar += 1
                semantic_scholar_succeeded = True
            except Exception as error:  # noqa: BLE001 - enrichment must not abort digest
                message = f"Semantic Scholar 摘要补全失败：{error}"
                LOGGER.warning(message)
                stats.errors.append(message)

        unresolved = [paper for paper in unresolved if not paper.abstract and paper.doi]
        if config.publisher_fallback and unresolved and config.publisher_requests_per_run:
            attempted = unresolved[: config.publisher_requests_per_run]
            results, errors = _publisher_fill(
                attempted,
                config.publisher_workers,
                publisher_client,
            )
            for paper, abstract in results:
                _apply_abstract(paper, abstract, "publisher_page")
                cache.put(paper, abstract, "publisher_page")
                stats.publisher += 1
            negative_candidates.update(paper.fingerprint for paper in attempted)
            stats.errors.extend(errors)
        elif semantic_scholar_succeeded:
            negative_candidates.update(paper.fingerprint for paper in unresolved)

        for paper in missing:
            if not paper.abstract and paper.fingerprint in negative_candidates:
                cache.put(paper, "", "not_found")
        stats.remaining_missing = sum(not paper.abstract for paper in papers)
    finally:
        cache.close()

    LOGGER.info(
        "摘要补全：初始缺失 %d；缓存命中 %d；Semantic Scholar %d；出版社页面 %d；仍缺失 %d",
        stats.initially_missing,
        stats.cache_hits,
        stats.semantic_scholar,
        stats.publisher,
        stats.remaining_missing,
    )
    return stats


def _semantic_scholar_fill(
    papers: list[Paper], api_key: str, client: RetryClient | None
) -> list[tuple[Paper, str]]:
    owned = client is None
    headers = {"x-api-key": api_key} if api_key else None
    active = client or RetryClient(timeout=45, max_retries=3)
    output: list[tuple[Paper, str]] = []
    try:
        for start in range(0, len(papers), 500):
            batch = papers[start : start + 500]
            response = active.request_json(
                "POST",
                SEMANTIC_SCHOLAR_BATCH,
                params={"fields": "title,abstract,externalIds"},
                json_body={"ids": [f"DOI:{paper.doi}" for paper in batch]},
                headers=headers,
            )
            if not isinstance(response, list):
                raise TypeError("Semantic Scholar batch 返回值不是列表")
            for paper, item in zip(batch, response, strict=False):
                if not isinstance(item, dict):
                    continue
                abstract = _clean_abstract(item.get("abstract"))
                if abstract and _same_paper(paper, item):
                    output.append((paper, abstract))
    finally:
        if owned:
            active.close()
    return output


def _publisher_fill(
    papers: list[Paper], workers: int, client: RetryClient | None
) -> tuple[list[tuple[Paper, str]], list[str]]:
    owned = client is None
    active = client or RetryClient(timeout=25, max_retries=2)
    results: list[tuple[Paper, str]] = []
    errors: list[str] = []

    def fetch(paper: Paper) -> tuple[Paper, str]:
        page = active.request_text(
            "GET",
            f"https://doi.org/{paper.doi}",
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        return paper, extract_abstract_from_html(page)

    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(fetch, paper): paper for paper in papers}
            for future in as_completed(futures):
                paper = futures[future]
                try:
                    _, abstract = future.result()
                    if abstract:
                        results.append((paper, abstract))
                except Exception as error:  # noqa: BLE001 - isolate publisher failures
                    errors.append(f"{paper.fingerprint}: {error}")
    finally:
        if owned:
            active.close()
    if len(errors) > 20:
        errors = [*errors[:20], f"另有 {len(errors) - 20} 个出版社页面请求失败"]
    return results, errors


def _apply_abstract(paper: Paper, abstract: str, source: str) -> None:
    paper.abstract = _clean_abstract(abstract)
    paper.extra["abstract_source"] = source
    paper.extra["abstract_enriched"] = True


def _same_paper(paper: Paper, item: dict[str, Any]) -> bool:
    external = item.get("externalIds") or {}
    returned_doi = str(external.get("DOI") or "").lower()
    if returned_doi and returned_doi == paper.doi:
        return True
    returned_title = str(item.get("title") or "")
    return SequenceMatcher(None, paper.title.casefold(), returned_title.casefold()).ratio() >= 0.82


def _clean_abstract(value: Any) -> str:
    cleaned = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned if 60 <= len(cleaned) <= 30000 else ""


class _AbstractHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: list[tuple[str, str]] = []
        self.json_ld: list[str] = []
        self.abstract_parts: list[str] = []
        self._script_parts: list[str] = []
        self._in_json_ld = False
        self._in_heading = False
        self._heading_parts: list[str] = []
        self._in_abstract = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.casefold(): value or "" for key, value in attrs}
        if tag == "meta":
            name = (values.get("name") or values.get("property") or "").casefold()
            if name in {"citation_abstract", "dc.description", "dcterms.abstract"}:
                self.meta.append((name, values.get("content", "")))
        elif tag == "script" and "ld+json" in values.get("type", "").casefold():
            self._in_json_ld = True
            self._script_parts = []
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if self._in_abstract:
                self._in_abstract = False
            self._in_heading = True
            self._heading_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_json_ld:
            self.json_ld.append("".join(self._script_parts))
            self._in_json_ld = False
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self._in_heading:
            heading = " ".join(self._heading_parts).strip().casefold().rstrip(":")
            self._in_abstract = heading == "abstract"
            self._in_heading = False

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._script_parts.append(data)
        elif self._in_heading:
            self._heading_parts.append(data)
        elif self._in_abstract:
            self.abstract_parts.append(data)


def extract_abstract_from_html(page: str) -> str:
    parser = _AbstractHTMLParser()
    parser.feed(page)
    for _, value in parser.meta:
        if abstract := _clean_abstract(value):
            return abstract
    for raw in parser.json_ld:
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        for value in _json_abstracts(parsed):
            if abstract := _clean_abstract(value):
                return abstract
    return _clean_abstract(" ".join(parser.abstract_parts))


def _json_abstracts(value: Any) -> list[str]:
    output: list[str] = []
    if isinstance(value, dict):
        abstract = value.get("abstract")
        if isinstance(abstract, str):
            output.append(abstract)
        types = value.get("@type")
        type_values = [types] if isinstance(types, str) else types or []
        if any("article" in str(item).casefold() for item in type_values):
            description = value.get("description")
            if isinstance(description, str):
                output.append(description)
        for nested in value.values():
            output.extend(_json_abstracts(nested))
    elif isinstance(value, list):
        for nested in value:
            output.extend(_json_abstracts(nested))
    return output
