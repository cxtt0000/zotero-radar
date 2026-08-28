from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from .config import ScreeningConfig
from .models import Paper, ScoredPaper
from .profile import ensure_title_index, transform_texts

LOGGER = logging.getLogger("zotero_radar.ranking")


def machine_rank(
    papers: list[Paper],
    profile: dict[str, Any],
    config: ScreeningConfig,
    excluded_fingerprints: set[str] | None = None,
) -> list[ScoredPaper]:
    excluded = excluded_fingerprints or set()
    library_fingerprints = set(profile.get("library_fingerprints", []))
    candidates = [
        paper
        for paper in papers
        if paper.fingerprint not in excluded and paper.fingerprint not in library_fingerprints
    ]
    if not candidates:
        return []

    texts = [paper.semantic_text for paper in candidates]
    if "library_tfidf" in profile:
        vectors = profile["vectorizer"].transform(texts)
        centroid = profile["tfidf_centroid"]
        recent_centroid = profile["recent_tfidf_centroid"]
        library_vectors = profile["library_tfidf"]
    else:
        # Compatibility with profiles generated before sparse lexical scoring.
        vectors = transform_texts(profile, texts)
        centroid = profile["centroid"]
        recent_centroid = profile["recent_centroid"]
        library_vectors = profile["library_vectors"]
    centroid_scores = np.clip(
        cosine_similarity(vectors, centroid.reshape(1, -1)).ravel(), 0, 1
    )
    recent_scores = np.clip(
        cosine_similarity(vectors, recent_centroid.reshape(1, -1)).ravel(), 0, 1
    )
    library_weights = np.asarray(profile["library_weights"])
    neighbor_scores = _weighted_neighbor_scores(
        vectors,
        library_vectors,
        library_weights,
        config.library_neighbor_count,
    )
    ensure_title_index(profile)
    title_vectors = profile["title_vectorizer"].transform(
        ["\n".join([paper.title, paper.title, " ".join(paper.tags)]) for paper in candidates]
    )
    title_centroid_scores = np.clip(
        cosine_similarity(
            title_vectors, profile["title_tfidf_centroid"].reshape(1, -1)
        ).ravel(),
        0,
        1,
    )
    title_recent_scores = np.clip(
        cosine_similarity(
            title_vectors, profile["recent_title_tfidf_centroid"].reshape(1, -1)
        ).ravel(),
        0,
        1,
    )
    title_neighbor_scores = _weighted_neighbor_scores(
        title_vectors,
        profile["library_title_tfidf"],
        library_weights,
        config.library_neighbor_count,
    )
    affinity = profile.get("journal_affinity", {})

    scored: list[ScoredPaper] = []
    for index, paper in enumerate(candidates):
        journal_score = float(affinity.get(paper.journal.casefold(), 0))
        journal_quality = float(paper.extra.get("journal_quality", 0.5))
        if paper.abstract:
            content_weight = 0.65
            neighbor_evidence = (
                content_weight * neighbor_scores[index]
                + (1 - content_weight) * title_neighbor_scores[index]
            )
            centroid_evidence = (
                content_weight * centroid_scores[index]
                + (1 - content_weight) * title_centroid_scores[index]
            )
            recent_evidence = (
                content_weight * recent_scores[index]
                + (1 - content_weight) * title_recent_scores[index]
            )
            evidence_confidence = 1.0
        else:
            neighbor_evidence = title_neighbor_scores[index]
            centroid_evidence = title_centroid_scores[index]
            recent_evidence = title_recent_scores[index]
            evidence_confidence = 0.45
        raw_score = (
            0.42 * neighbor_evidence
            + 0.30 * centroid_evidence
            + 0.22 * recent_evidence
            + 0.05 * journal_score
            + 0.01 * journal_quality
        )
        if raw_score < config.min_machine_score:
            continue
        scored.append(
            ScoredPaper(
                paper=paper,
                machine_score=round(float(raw_score), 6),
                score_parts={
                    "library_neighbors": round(float(neighbor_evidence), 6),
                    "long_term": round(float(centroid_evidence), 6),
                    "recent": round(float(recent_evidence), 6),
                    "title_neighbors": round(float(title_neighbor_scores[index]), 6),
                    "title_long_term": round(float(title_centroid_scores[index]), 6),
                    "title_recent": round(float(title_recent_scores[index]), 6),
                    "journal": round(journal_score, 6),
                    "journal_quality": round(journal_quality, 6),
                    "metadata_confidence": evidence_confidence,
                    "raw_combined": round(float(raw_score), 6),
                },
            )
        )
    scored.sort(key=lambda item: item.machine_score, reverse=True)
    output: list[ScoredPaper] = []
    journal_counts: dict[str, int] = defaultdict(int)
    for item in scored:
        journal_key = item.paper.journal.casefold() or "unknown"
        if journal_counts[journal_key] >= config.machine_max_per_journal:
            continue
        output.append(item)
        journal_counts[journal_key] += 1
        if len(output) >= config.machine_candidate_limit:
            break
    _calibrate_machine_scores(output)
    LOGGER.info(
        "机器筛选：%d 篇有效文献 -> %d 篇 AI 候选（单刊最多 %d 篇）",
        len(candidates),
        len(output),
        config.machine_max_per_journal,
    )
    if output:
        raw_scores = [item.score_parts["raw_combined"] for item in output]
        calibrated_scores = [item.machine_score for item in output]
        LOGGER.info(
            "机器分校准：原始 %.3f–%.3f -> 展示/混合 %.1f–%.1f",
            min(raw_scores),
            max(raw_scores),
            min(calibrated_scores) * 100,
            max(calibrated_scores) * 100,
        )
    return output


def _calibrate_machine_scores(scored: list[ScoredPaper]) -> None:
    """Spread daily scores while preserving raw lexical similarity for auditing."""
    if not scored:
        return
    raw = np.asarray([item.machine_score for item in scored], dtype=float)
    if len(raw) == 1:
        percentiles = np.asarray([0.5])
    else:
        order = np.argsort(raw, kind="stable")
        ranks = np.empty(len(raw), dtype=float)
        ranks[order] = np.arange(len(raw), dtype=float)
        percentiles = ranks / (len(raw) - 1)
    absolute = np.clip(raw / 0.30, 0, 1)
    calibrated = 0.65 * percentiles + 0.35 * absolute
    for item, percentile, score in zip(scored, percentiles, calibrated, strict=True):
        item.score_parts["relative_percentile"] = round(float(percentile), 6)
        item.machine_score = round(float(score), 6)


def finalize_ranked(
    candidates: list[ScoredPaper], config: ScreeningConfig, ai_was_used: bool
) -> list[ScoredPaper]:
    for item in candidates:
        if ai_was_used and item.ai_score is not None:
            item.final_score = round(
                config.machine_weight * item.machine_score * 100
                + config.ai_weight * item.ai_score,
                1,
            )
        else:
            item.final_score = round(item.machine_score * 100, 1)
        if not item.summary:
            item.summary = _fallback_summary(item.paper)
        if not item.reason:
            recent = item.score_parts.get("recent", 0)
            long_term = item.score_parts.get("long_term", 0)
            focus = "近期兴趣" if recent > long_term else "长期画像"
            item.reason = f"与{focus}的本地语义相似度较高。"
        item.decision = item.decision or "recommend"

    candidates.sort(key=lambda item: item.final_score or 0, reverse=True)
    selected: list[ScoredPaper] = []
    journal_counts: dict[str, int] = defaultdict(int)
    for item in candidates:
        if (item.final_score or 0) < config.min_final_score:
            continue
        if ai_was_used and item.decision == "skip":
            continue
        journal_key = item.paper.journal.casefold() or "unknown"
        if journal_counts[journal_key] >= config.max_per_journal:
            continue
        item.selected = True
        selected.append(item)
        journal_counts[journal_key] += 1
        if len(selected) >= config.daily_limit:
            break
    LOGGER.info("最终筛选：推荐 %d 篇", len(selected))
    return selected


def _weighted_neighbor_scores(
    candidates: Any,
    library: Any,
    weights: np.ndarray,
    requested_neighbors: int,
) -> np.ndarray:
    library_size = library.shape[0]
    candidate_count = candidates.shape[0]
    if library_size == 0:
        return np.zeros(candidate_count)
    neighbors = min(max(1, requested_neighbors), library_size)
    output = np.empty(candidate_count, dtype=float)
    batch_size = 256
    for start in range(0, candidate_count, batch_size):
        similarities = np.clip(
            cosine_similarity(candidates[start : start + batch_size], library), 0, 1
        )
        if neighbors == library_size:
            indexes = np.tile(np.arange(library_size), (len(similarities), 1))
        else:
            indexes = np.argpartition(similarities, -neighbors, axis=1)[:, -neighbors:]
        selected_sim = np.take_along_axis(similarities, indexes, axis=1)
        selected_weights = weights[indexes]
        weighted = np.sum(selected_sim * selected_weights, axis=1) / np.clip(
            np.sum(selected_weights, axis=1), 1e-8, None
        )
        output[start : start + len(weighted)] = weighted
    return output


def _fallback_summary(paper: Paper) -> str:
    if paper.abstract:
        sentence = paper.abstract.split(". ", 1)[0].strip()
        return sentence[:300] + ("…" if len(sentence) > 300 else "")
    return "该记录暂未提供摘要，请通过标题与原文链接进一步判断。"
