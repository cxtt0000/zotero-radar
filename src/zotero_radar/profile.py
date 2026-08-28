from __future__ import annotations

import hashlib
import logging
import math
import warnings
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

import joblib
import numpy as np
from sklearn.cluster import KMeans
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import normalize

from .config import ProfileConfig
from .models import Paper
from .utils import atomic_write_json, clip_text, iso_z, parse_datetime, read_json, utc_now

LOGGER = logging.getLogger("zotero_radar.profile")

GENERIC_SCIENCE_TERMS = {
    "analysis",
    "approach",
    "based",
    "demonstrate",
    "different",
    "find",
    "found",
    "investigate",
    "investigated",
    "new",
    "paper",
    "present",
    "propose",
    "result",
    "results",
    "show",
    "shows",
    "study",
    "using",
    "work",
}
PROFILE_STOP_WORDS = sorted(set(ENGLISH_STOP_WORDS).union(GENERIC_SCIENCE_TERMS))


class ProfileError(RuntimeError):
    pass


class ProfileStore:
    def __init__(self, root: Path) -> None:
        self.root = root / "profile"
        self.binary_path = self.root / "current.joblib"
        self.summary_path = self.root / "current.json"
        self.text_path = self.root / "current.txt"
        self.ai_map_cache_path = self.root / "ai_map_cache.json"

    def exists(self) -> bool:
        return self.binary_path.exists() and self.summary_path.exists()

    def load(self) -> dict[str, Any]:
        if not self.exists():
            raise ProfileError("尚未生成画像；请先运行 zotero-radar profile")
        return joblib.load(self.binary_path)

    def summary(self) -> dict[str, Any]:
        return read_json(self.summary_path, {})

    def is_due(self, refresh_days: int) -> bool:
        generated = parse_datetime(self.summary().get("generated_at"))
        return generated is None or utc_now() - generated >= timedelta(days=refresh_days)

    def save(self, artifact: dict[str, Any], summary: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.binary_path.with_suffix(".joblib.tmp")
        joblib.dump(artifact, temporary, compress=3)
        temporary.replace(self.binary_path)
        atomic_write_json(self.summary_path, summary)
        self.text_path.write_text(_readable_profile_text(summary), encoding="utf-8")


def _readable_profile_text(summary: dict[str, Any]) -> str:
    ai_profile = summary.get("ai_profile") or {}
    lines = [str(summary.get("summary", "")).strip()]
    recent = str(ai_profile.get("recent_summary", "")).strip()
    if recent:
        lines.extend(["", f"近期关注：{recent}"])
    sections = (
        ("稳定核心", "stable_core"),
        ("材料体系", "material_systems"),
        ("关键机制", "mechanisms"),
        ("研究方法", "methods"),
        ("AI 方法", "ai_methods"),
    )
    for label, key in sections:
        values = ai_profile.get(key) or []
        if values:
            lines.extend(["", f"{label}：" + "；".join(str(value) for value in values)])
    lines.extend(
        [
            "",
            f"画像来源：{summary.get('summary_source', 'local')}",
            f"使用文献：{summary.get('item_count', 0)} 篇（有摘要 {summary.get('abstract_count', 0)} 篇）",
        ]
    )
    return "\n".join(lines).strip() + "\n"


def build_profile(papers: list[Paper], config: ProfileConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    started = perf_counter()
    usable = [paper for paper in papers if paper.title and len(paper.semantic_text) >= 20]
    if len(usable) < 3:
        raise ProfileError("可用于画像的文献少于 3 篇；请检查 Zotero 库或筛选配置")
    abstract_count = sum(bool(paper.abstract) for paper in usable)
    LOGGER.info(
        "[画像 2/6] 文本预处理：收到 %d 篇，实际使用 %d 篇，其中 %d 篇有摘要",
        len(papers),
        len(usable),
        abstract_count,
    )

    vectorizer = TfidfVectorizer(
        lowercase=True,
        strip_accents="unicode",
        stop_words=PROFILE_STOP_WORDS,
        ngram_range=(1, 2),
        min_df=1 if len(usable) < 40 else 2,
        max_df=0.95 if len(usable) >= 20 else 1.0,
        max_features=config.max_features,
        sublinear_tf=True,
        norm="l2",
    )
    tfidf = vectorizer.fit_transform([paper.semantic_text for paper in usable])
    if tfidf.shape[1] < 2:
        raise ProfileError("文献文本特征过少，无法形成可靠画像")
    LOGGER.info("[画像 3/6] TF-IDF：提取 %d 个有效语义特征", tfidf.shape[1])

    dimensions = min(config.svd_dimensions, tfidf.shape[0] - 1, tfidf.shape[1] - 1)
    reducer: TruncatedSVD | None = None
    if dimensions >= 2:
        reducer = TruncatedSVD(n_components=dimensions, random_state=42)
        vectors = normalize(reducer.fit_transform(tfidf))
    else:
        vectors = normalize(tfidf.toarray())

    LOGGER.info("[画像 4/6] 语义降维：%d 维；开始计算局部密度与保守离群权重", dimensions)
    density = _density_scores(vectors)
    outlier_weights, outlier_cutoff = _robust_outlier_weights(
        density, config.outlier_floor, config.outlier_quantile
    )
    recency_weights, recent_mask = _recency_weights(usable, config)
    quality_weights = np.asarray([_content_quality(paper) for paper in usable])
    weights = outlier_weights * recency_weights * quality_weights
    weights = np.clip(weights, 0.01, None)

    centroid = normalize(np.average(vectors, axis=0, weights=weights).reshape(1, -1))[0]
    recent_indices = np.flatnonzero(recent_mask)
    if len(recent_indices) < min(5, len(usable)):
        order = sorted(
            range(len(usable)),
            key=lambda idx: parse_datetime(usable[idx].added_at) or parse_datetime("1970-01-01"),
            reverse=True,
        )
        recent_indices = np.asarray(order[: max(3, min(len(usable), len(usable) // 5 or 3))])
    recent_centroid = normalize(
        np.average(vectors[recent_indices], axis=0, weights=weights[recent_indices]).reshape(1, -1)
    )[0]
    tfidf_centroid = _tfidf_centroid(tfidf, weights)
    recent_tfidf_centroid = _tfidf_centroid(
        tfidf[recent_indices], weights[recent_indices]
    )

    top_terms = _top_terms(tfidf, vectorizer, weights, limit=18)
    recent_terms = _top_terms(
        tfidf[recent_indices], vectorizer, weights[recent_indices], limit=12
    )
    LOGGER.info("[画像 5/6] 聚类主题并选取代表文献")
    themes, representative_groups = _themes(
        tfidf, vectors, vectorizer, weights, config.clusters, usable
    )
    profile_samples = _profile_samples(
        usable, representative_groups, recent_indices, weights, max_samples=50
    )
    profile_records = [_profile_record(paper, ["full_library"]) for paper in usable]
    journals = _journal_preferences(usable, weights)
    source_fingerprint = hashlib.sha256(
        "\n".join(sorted(paper.fingerprint for paper in usable)).encode("utf-8")
    ).hexdigest()
    generated_at = iso_z()
    outlier_count = int(np.sum(outlier_weights < 0.999999))
    deterministic_summary = _profile_text(
        top_terms,
        recent_terms,
        themes,
        journals,
        len(usable),
        abstract_count,
        outlier_count,
    )
    title_vectorizer = TfidfVectorizer(
        lowercase=True,
        strip_accents="unicode",
        stop_words=PROFILE_STOP_WORDS,
        ngram_range=(1, 2),
        min_df=1,
        max_df=1.0,
        max_features=min(config.max_features, 8000),
        sublinear_tf=True,
        norm="l2",
    )
    title_tfidf = title_vectorizer.fit_transform(
        [_paper_title_text(paper.title, paper.tags) for paper in usable]
    )
    title_centroid = _tfidf_centroid(title_tfidf, weights)
    recent_title_centroid = _tfidf_centroid(
        title_tfidf[recent_indices], weights[recent_indices]
    )

    summary: dict[str, Any] = {
        "version": 5,
        "generated_at": generated_at,
        "source_fingerprint": source_fingerprint,
        "fetched_item_count": len(papers),
        "item_count": len(usable),
        "excluded_item_count": len(papers) - len(usable),
        "abstract_count": abstract_count,
        "abstract_coverage": round(abstract_count / len(usable), 4),
        "downweighted_outliers": outlier_count,
        "outlier_analysis": {
            "method": "bottom_local_density_quantile",
            "quantile": config.outlier_quantile,
            "count": outlier_count,
            "percentage": round(outlier_count / len(usable), 4),
            "minimum_weight": config.outlier_floor,
            "density_cutoff": round(float(outlier_cutoff), 6),
            "weight_distribution": {
                "min": round(float(np.min(outlier_weights)), 4),
                "median": round(float(np.median(outlier_weights)), 4),
                "max": round(float(np.max(outlier_weights)), 4),
            },
        },
        "recent_item_count": len(recent_indices),
        "top_terms": top_terms,
        "recent_terms": recent_terms,
        "themes": themes,
        "journal_preferences": journals,
        "profile_sample_count": len(profile_samples),
        "ai_input_item_count": len(profile_records),
        "local_profile": {
            "long_term_topics": [theme["name"] for theme in themes],
            "long_term_keywords": top_terms,
            "recent_keywords": recent_terms,
            "core_journals": [entry["name"] for entry in journals[:12]],
        },
        "ai_profile": None,
        "summary": deterministic_summary,
        "summary_source": "local",
    }
    artifact: dict[str, Any] = {
        "version": 5,
        "metadata": summary,
        "vectorizer": vectorizer,
        "reducer": reducer,
        "centroid": centroid,
        "recent_centroid": recent_centroid,
        "tfidf_centroid": tfidf_centroid,
        "recent_tfidf_centroid": recent_tfidf_centroid,
        "library_tfidf": tfidf.astype(np.float32),
        "title_vectorizer": title_vectorizer,
        "library_title_tfidf": title_tfidf.astype(np.float32),
        "title_tfidf_centroid": title_centroid,
        "recent_title_tfidf_centroid": recent_title_centroid,
        "library_vectors": vectors.astype(np.float32),
        "library_weights": weights.astype(np.float32),
        "library_fingerprints": [paper.fingerprint for paper in usable],
        "journal_affinity": {entry["name"].lower(): entry["weight"] for entry in journals},
        "profile_samples": profile_samples,
        "profile_records": profile_records,
    }
    LOGGER.info(
        "[画像 6/6] 本地数值画像完成：%d 篇文献、%d 个主题、%d 篇保守离群降权，耗时 %.1f 秒",
        len(usable),
        len(themes),
        outlier_count,
        perf_counter() - started,
    )
    return artifact, summary


def ensure_title_index(artifact: dict[str, Any]) -> None:
    """Lazily add title-only evidence to profiles created before version 5."""
    required = {
        "title_vectorizer",
        "library_title_tfidf",
        "title_tfidf_centroid",
        "recent_title_tfidf_centroid",
    }
    if required.issubset(artifact):
        return
    records = artifact.get("profile_records") or []
    weights = np.asarray(artifact.get("library_weights", []), dtype=float)
    if not records or len(records) != len(weights):
        raise ProfileError("旧画像缺少构建标题索引所需的全库记录")
    title_vectorizer = TfidfVectorizer(
        lowercase=True,
        strip_accents="unicode",
        stop_words=PROFILE_STOP_WORDS,
        ngram_range=(1, 2),
        min_df=1,
        max_df=1.0,
        max_features=8000,
        sublinear_tf=True,
        norm="l2",
    )
    title_tfidf = title_vectorizer.fit_transform(
        [
            _paper_title_text(str(record.get("title", "")), record.get("tags") or [])
            for record in records
        ]
    )
    recent_count = max(1, min(int(artifact.get("metadata", {}).get("recent_item_count", 1)), len(records)))
    recent_indices = sorted(
        range(len(records)),
        key=lambda index: parse_datetime(records[index].get("added_at"))
        or parse_datetime("1970-01-01"),
        reverse=True,
    )[:recent_count]
    artifact.update(
        {
            "title_vectorizer": title_vectorizer,
            "library_title_tfidf": title_tfidf.astype(np.float32),
            "title_tfidf_centroid": _tfidf_centroid(title_tfidf, weights),
            "recent_title_tfidf_centroid": _tfidf_centroid(
                title_tfidf[recent_indices], weights[recent_indices]
            ),
        }
    )


def _paper_title_text(title: str, tags: list[str]) -> str:
    return "\n".join(part for part in [title, title, " ".join(tags)] if part)


def _tfidf_centroid(matrix: Any, weights: np.ndarray) -> np.ndarray:
    weighted_sum = matrix.multiply(weights.reshape(-1, 1)).sum(axis=0)
    return normalize(np.asarray(weighted_sum))[0].astype(np.float32)


def transform_texts(artifact: dict[str, Any], texts: list[str]) -> np.ndarray:
    tfidf = artifact["vectorizer"].transform(texts)
    reducer = artifact.get("reducer")
    if reducer is not None:
        return normalize(reducer.transform(tfidf))
    return normalize(tfidf.toarray())


def recommend_journals(summary: dict[str, Any], limit: int = 15) -> list[dict[str, Any]]:
    recommendations = []
    for entry in summary.get("journal_preferences", [])[:limit]:
        recommendations.append(
            {
                "name": entry["name"],
                "issn": entry.get("issn", ""),
                "library_items": entry.get("count", 0),
                "preference_weight": entry.get("weight", 0),
                "providers": ["crossref", "openalex"],
                "enabled": True,
                "reason": "该期刊在你的核心文献中出现频繁，已按离群度和添加时间加权。",
            }
        )
    return recommendations


def _density_scores(vectors: np.ndarray) -> np.ndarray:
    neighbors = min(8, len(vectors))
    model = NearestNeighbors(metric="cosine", n_neighbors=neighbors)
    model.fit(vectors)
    distances, _ = model.kneighbors(vectors)
    similarities = 1 - distances[:, 1:] if neighbors > 1 else np.ones((len(vectors), 1))
    return np.mean(np.clip(similarities, 0, 1), axis=1)


def _robust_outlier_weights(
    density: np.ndarray, floor: float, quantile: float
) -> tuple[np.ndarray, float]:
    """Only downweight the lowest-density tail; legitimate small topics stay neutral."""
    cutoff = float(np.quantile(density, quantile))
    minimum = float(np.min(density))
    weights = np.ones_like(density)
    mask = density < cutoff
    if not np.any(mask) or cutoff - minimum < 1e-8:
        return weights, cutoff
    scaled = np.clip((density[mask] - minimum) / (cutoff - minimum), 0, 1)
    weights[mask] = floor + (1 - floor) * np.sqrt(scaled)
    return weights, cutoff


def _recency_weights(papers: list[Paper], config: ProfileConfig) -> tuple[np.ndarray, np.ndarray]:
    now = utc_now()
    result = []
    recent = []
    half_life = max(config.recent_days / 2, 1)
    for paper in papers:
        added = parse_datetime(paper.added_at)
        days = max((now - added).days, 0) if added else config.recent_days * 3
        boost = config.recent_weight * math.exp(-math.log(2) * days / half_life)
        result.append(1 + boost)
        recent.append(days <= config.recent_days)
    return np.asarray(result), np.asarray(recent, dtype=bool)


def _content_quality(paper: Paper) -> float:
    if len(paper.abstract) >= 300:
        return 1.0
    if paper.abstract:
        return 0.75
    return 0.45


def _top_terms(tfidf: Any, vectorizer: TfidfVectorizer, weights: np.ndarray, limit: int) -> list[str]:
    weighted = tfidf.multiply(weights.reshape(-1, 1)).sum(axis=0)
    scores = np.asarray(weighted).ravel()
    names = vectorizer.get_feature_names_out()
    phrase_boost = np.asarray([1.18 if " " in str(name) else 1.0 for name in names])
    order = np.argsort(scores * phrase_boost)[::-1]
    selected: list[str] = []
    for index in order:
        term = str(names[index])
        if len(term) < 3 or term.isnumeric():
            continue
        if " " not in term and any(term in phrase.split() for phrase in selected if " " in phrase):
            continue
        if " " in term and any(set(term.split()) == set(existing.split()) for existing in selected):
            continue
        selected.append(term)
        if len(selected) >= limit:
            break
    return selected


def _themes(
    tfidf: Any,
    vectors: np.ndarray,
    vectorizer: TfidfVectorizer,
    weights: np.ndarray,
    requested_clusters: int,
    papers: list[Paper],
) -> tuple[list[dict[str, Any]], list[list[int]]]:
    unique_vectors = len(np.unique(np.round(vectors, decimals=7), axis=0))
    clusters = min(
        requested_clusters,
        max(2, round(math.sqrt(len(vectors) / 2))),
        len(vectors),
        unique_vectors,
    )
    if clusters < 2:
        terms = _top_terms(tfidf, vectorizer, weights, limit=6)
        indexes = np.arange(len(vectors))
        representatives = _representative_indexes(vectors, indexes, weights, limit=6)
        return (
            [
                {
                    "name": " / ".join(terms[:3]),
                    "terms": terms,
                    "items": len(vectors),
                    "weight": 1.0,
                    "representative_papers": [
                        _paper_reference(papers[index]) for index in representatives[:3]
                    ],
                }
            ],
            [representatives],
        )
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Could not find the number of physical cores")
        labels = KMeans(n_clusters=clusters, random_state=42, n_init=10).fit_predict(vectors)
    output: list[tuple[dict[str, Any], list[int]]] = []
    total_weight = float(weights.sum())
    for label in range(clusters):
        indexes = np.flatnonzero(labels == label)
        if not len(indexes):
            continue
        terms = _top_terms(tfidf[indexes], vectorizer, weights[indexes], limit=6)
        representatives = _representative_indexes(vectors, indexes, weights, limit=6)
        output.append(
            (
                {
                    "name": " / ".join(terms[:3]),
                    "terms": terms,
                    "items": len(indexes),
                    "weight": round(float(weights[indexes].sum() / total_weight), 4),
                    "representative_papers": [
                        _paper_reference(papers[index]) for index in representatives[:3]
                    ],
                },
                representatives,
            )
        )
    output.sort(key=lambda item: item[0]["weight"], reverse=True)
    return [item[0] for item in output], [item[1] for item in output]


def _representative_indexes(
    vectors: np.ndarray,
    indexes: np.ndarray,
    weights: np.ndarray,
    limit: int,
) -> list[int]:
    subset = vectors[indexes]
    center = normalize(
        np.average(subset, axis=0, weights=weights[indexes]).reshape(1, -1)
    )[0]
    similarities = cosine_similarity(subset, center.reshape(1, -1)).ravel()
    relative_weights = weights[indexes] / max(float(np.max(weights[indexes])), 1e-8)
    scores = similarities * (0.85 + 0.15 * relative_weights)
    order = np.argsort(scores)[::-1][:limit]
    return [int(indexes[position]) for position in order]


def _paper_reference(paper: Paper) -> dict[str, str]:
    return {
        "title": paper.title,
        "journal": paper.journal,
        "published_at": paper.published_at,
    }


def _profile_samples(
    papers: list[Paper],
    representative_groups: list[list[int]],
    recent_indices: np.ndarray,
    weights: np.ndarray,
    max_samples: int,
) -> list[dict[str, Any]]:
    reasons: dict[int, set[str]] = defaultdict(set)
    ordered: list[int] = []

    def add(index: int, reason: str) -> None:
        if index not in reasons:
            ordered.append(index)
        reasons[index].add(reason)

    for theme_number, group in enumerate(representative_groups, 1):
        for index in group:
            add(index, f"theme_{theme_number}")
    recent_order = sorted(
        (int(index) for index in recent_indices),
        key=lambda index: parse_datetime(papers[index].added_at) or parse_datetime("1970-01-01"),
        reverse=True,
    )
    for index in recent_order[:12]:
        add(index, "recent")
    for index in np.argsort(weights)[::-1][:8]:
        add(int(index), "high_weight")

    samples: list[dict[str, Any]] = []
    for index in ordered[:max_samples]:
        samples.append(_profile_record(papers[index], sorted(reasons[index])))
    return samples


def _profile_record(paper: Paper, selection: list[str]) -> dict[str, Any]:
    return {
        "id": paper.fingerprint,
        "title": paper.title,
        "abstract": clip_text(paper.abstract, 1400) if paper.abstract else "[摘要缺失]",
        "authors": paper.authors[:6],
        "journal": paper.journal,
        "published_at": paper.published_at,
        "added_at": paper.added_at,
        "tags": paper.tags[:8],
        "selection": selection,
    }


def _journal_preferences(papers: list[Paper], weights: np.ndarray) -> list[dict[str, Any]]:
    totals: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    issns: dict[str, str] = {}
    display: dict[str, str] = {}
    for paper, weight in zip(papers, weights, strict=True):
        if not paper.journal:
            continue
        key = paper.journal.casefold()
        totals[key] += float(weight)
        counts[key] += 1
        display[key] = paper.journal
        if paper.issn:
            issns[key] = paper.issn[0]
    maximum = max(totals.values(), default=1)
    return [
        {
            "name": display[key],
            "issn": issns.get(key, ""),
            "count": counts[key],
            "weight": round(value / maximum, 4),
        }
        for key, value in sorted(totals.items(), key=lambda item: item[1], reverse=True)
    ]


def _profile_text(
    top_terms: list[str],
    recent_terms: list[str],
    themes: list[dict[str, Any]],
    journals: list[dict[str, Any]],
    item_count: int,
    abstract_count: int,
    outlier_count: int,
) -> str:
    theme_text = "；".join(theme["name"] for theme in themes[:3])
    journal_text = "、".join(item["name"] for item in journals[:3]) or "尚未形成稳定期刊偏好"
    text = (
        f"本画像实际使用 {item_count} 篇文献，其中 {abstract_count} 篇含摘要。"
        f"长期兴趣集中在 {theme_text or '、'.join(top_terms[:6])}；"
        f"近期更关注 {'、'.join(recent_terms[:6]) or '与长期画像相近的方向'}。"
        f"核心来源包括 {journal_text}。仅对局部语义密度最低的 {outlier_count} 篇文献进行离群降权。"
    )
    return clip_text(text, 360)
