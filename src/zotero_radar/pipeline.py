from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

from .config import AppConfig
from .emailer import render_digest, render_review, send_digest
from .enrichment import enrich_missing_abstracts
from .fetcher import fetch_all
from .llm import enrich_profile_summary, judge_candidates, make_client
from .profile import ProfileStore, build_profile, ensure_title_index, recommend_journals
from .ranking import finalize_ranked, machine_rank
from .storage import RunArchive, StateStore, prune_runs
from .utils import atomic_write_json, iso_z, utc_now
from .zotero import ZoteroClient

LOGGER = logging.getLogger("zotero_radar.pipeline")


@dataclass(slots=True)
class RunResult:
    status: str
    run_dir: Path
    fetched_count: int = 0
    candidate_count: int = 0
    selected_count: int = 0
    email_sent: bool = False
    profile_refreshed: bool = False
    message: str = ""


def refresh_profile(
    config: AppConfig,
    *,
    force: bool = False,
    allow_ai: bool = True,
) -> tuple[dict[str, Any], dict[str, Any], bool, list[str]]:
    store = ProfileStore(config.storage.root)
    errors: list[str] = []
    cached_summary = store.summary() if store.exists() else {}
    cache_compatible = int(cached_summary.get("version", 0)) >= 4
    if (
        not force
        and store.exists()
        and cache_compatible
        and not store.is_due(config.profile.refresh_days)
    ):
        artifact = store.load()
        summary = cached_summary
        if "title_vectorizer" not in artifact:
            ensure_title_index(artifact)
            summary["version"] = 5
            artifact["metadata"] = summary
            store.save(artifact, summary)
            LOGGER.info("[画像 1/6] 已为旧缓存补建标题专用索引；未调用 AI")
        LOGGER.info(
            "[画像 1/6] 数值画像仍在 %d 天有效期内：复用 %d 篇文献生成的缓存",
            config.profile.refresh_days,
            summary.get("item_count", 0),
        )
        if (
            allow_ai
            and config.ai.enabled
            and config.profile.ai_summary
            and summary.get("summary_source") == "local"
        ):
            _enrich_cached_profile(config, store, artifact, summary, errors)
        return artifact, summary, False, errors

    if store.exists() and not cache_compatible:
        LOGGER.info("检测到旧版画像格式，将自动重建以应用新的停用词和保守离群算法")

    LOGGER.info("[画像 1/6] 正在从 Zotero 读取全部顶层文献")
    started = perf_counter()
    zotero = ZoteroClient(config.zotero)
    papers = zotero.fetch_library()
    artifact, summary = build_profile(papers, config.profile)
    summary["zotero_scan"] = zotero.last_stats
    summary["fetched_item_count"] = zotero.last_stats.get("top_level_items", len(papers))
    summary["eligible_item_count"] = len(papers)
    artifact["metadata"] = summary
    reused_ai_profile = False
    if (
        cached_summary.get("source_fingerprint") == summary.get("source_fingerprint")
        and cached_summary.get("ai_profile")
    ):
        summary["ai_profile"] = cached_summary["ai_profile"]
        summary["ai_profile_generation"] = cached_summary.get("ai_profile_generation", {})
        summary["summary"] = cached_summary["ai_profile"]["summary"]
        summary["summary_source"] = cached_summary.get("summary_source", "cached_ai")
        artifact["metadata"] = summary
        reused_ai_profile = True
        LOGGER.info("[画像 AI] 文献库指纹未变化，直接继承已有高质量 AI 文字画像")
    if allow_ai and config.ai.enabled and config.profile.ai_summary and not reused_ai_profile:
        try:
            client = make_client(config.ai)
            if client:
                records = artifact.get("profile_records", [])
                LOGGER.info(
                    "[画像 AI] 调用 %s/%s，%d 篇文献将全部分批进入 AI",
                    client.provider_label,
                    client.model,
                    len(records),
                )
                ai_profile, diagnostics = enrich_profile_summary(
                    client,
                    summary,
                    records,
                    config.ai.language,
                    config.profile.ai_profile_batch_size,
                    store.ai_map_cache_path,
                )
                summary["ai_profile"] = ai_profile
                summary["ai_profile_generation"] = diagnostics
                summary["summary"] = ai_profile["summary"]
                summary["summary_source"] = f"{client.provider_label}/{client.model}"
                artifact["metadata"] = summary
                LOGGER.info("[画像 AI] 结构化文字画像生成完成")
        except Exception as error:
            message = f"画像 AI 摘要失败，已使用本地摘要：{error}"
            LOGGER.exception(message)
            errors.append(message)
    store.save(artifact, summary)
    suggestions = recommend_journals(summary)
    atomic_write_json(config.storage.root / "journal_suggestions.json", suggestions)
    LOGGER.info(
        "画像已更新：实际使用 %d 篇，摘要 %d 篇，文字来源 %s，总耗时 %.1f 秒",
        summary.get("item_count", 0),
        summary.get("abstract_count", 0),
        summary.get("summary_source", "local"),
        perf_counter() - started,
    )
    LOGGER.info("期刊建议写入 %s", config.storage.root / "journal_suggestions.json")
    return artifact, summary, True, errors


def _enrich_cached_profile(
    config: AppConfig,
    store: ProfileStore,
    artifact: dict[str, Any],
    summary: dict[str, Any],
    errors: list[str],
) -> None:
    try:
        client = make_client(config.ai)
        if not client:
            return
        records = artifact.get("profile_records", [])
        LOGGER.info(
            "[画像 AI] 缓存只有本地文字说明，现用 %s/%s 分批处理全部 %d 篇文献",
            client.provider_label,
            client.model,
            len(records),
        )
        ai_profile, diagnostics = enrich_profile_summary(
            client,
            summary,
            records,
            config.ai.language,
            config.profile.ai_profile_batch_size,
            store.ai_map_cache_path,
        )
        summary["ai_profile"] = ai_profile
        summary["ai_profile_generation"] = diagnostics
        summary["summary"] = ai_profile["summary"]
        summary["summary_source"] = f"{client.provider_label}/{client.model}"
        artifact["metadata"] = summary
        store.save(artifact, summary)
        LOGGER.info("[画像 AI] 缓存文字画像已升级，无需重新计算向量")
    except Exception as error:
        message = f"画像 AI 摘要失败，继续使用本地摘要：{error}"
        LOGGER.exception(message)
        errors.append(message)


def run_pipeline(
    config: AppConfig,
    *,
    force_profile: bool = False,
    dry_run: bool = False,
    allow_ai: bool = True,
    allow_send: bool = True,
) -> RunResult:
    pipeline_started = perf_counter()
    config.storage.root.mkdir(parents=True, exist_ok=True)
    run_at = utc_now()
    archive = RunArchive(config.storage.root)
    manifest: dict[str, Any] = {
        "version": 1,
        "started_at": iso_z(run_at),
        "status": "running",
        "dry_run": dry_run,
        "ai_enabled": bool(allow_ai and config.ai.enabled),
    }
    archive.write_json("manifest.json", manifest)
    LOGGER.info("Zotero Radar 开始运行；审计目录：%s", archive.path)

    try:
        LOGGER.info("[1/6] 准备兴趣画像")
        profile, profile_summary, refreshed, profile_errors = refresh_profile(
            config, force=force_profile, allow_ai=allow_ai
        )
        archive.write_json("profile_used.json", profile_summary)
        enabled_journals = [journal for journal in config.sources.journals if journal.enabled]
        if not enabled_journals:
            suggestions_path = config.storage.root / "journal_suggestions.json"
            manifest.update(
                {
                    "status": "awaiting_journal_review",
                    "completed_at": iso_z(),
                    "profile_refreshed": refreshed,
                    "suggestions_path": str(suggestions_path),
                }
            )
            archive.write_json("manifest.json", manifest)
            return RunResult(
                status="awaiting_journal_review",
                run_dir=archive.path,
                profile_refreshed=refreshed,
                message=f"画像已生成，请审核期刊建议：{suggestions_path}",
            )

        state = StateStore(config.storage.root, config.storage.sent_history_days)
        lookback_start = run_at - timedelta(days=config.sources.lookback_days)
        last_success = state.last_success_at()
        if last_success:
            overlap_start = last_success - timedelta(hours=config.sources.overlap_hours)
            since = max(lookback_start, overlap_start)
        else:
            since = lookback_start

        LOGGER.info(
            "[2/6] 抓取 %d 本期刊：%s 至 %s",
            len(enabled_journals),
            since.date(),
            run_at.date(),
        )
        papers, source_errors = fetch_all(config.sources, since, run_at)
        enrichment = enrich_missing_abstracts(
            papers,
            config.sources,
            config.storage.root,
        )
        archive.write_papers("fetched.json", papers)
        archive.write_json("source_errors.json", source_errors)
        archive.write_json("abstract_enrichment.json", enrichment.to_dict())
        expected_requests = sum(
            len(journal.providers or config.sources.providers) for journal in enabled_journals
        )
        if source_errors and len(source_errors) >= expected_requests:
            raise RuntimeError("所有已配置的文献源都请求失败；本次不会推进抓取游标")
        LOGGER.info("[3/6] 本地机器评分：输入 %d 篇去重后新文献", len(papers))
        candidates = machine_rank(
            papers,
            profile,
            config.screening,
            excluded_fingerprints=state.sent_fingerprints(),
        )
        archive.write_scored("machine_candidates.json", candidates)

        ai_errors: list[str] = []
        ai_was_used = False
        ai_provider = "未启用"
        ai_model = "本地机器筛选"
        if allow_ai and config.ai.enabled and candidates:
            try:
                client = make_client(config.ai)
                if client:
                    LOGGER.info(
                        "[4/6] AI 复评：%s/%s，共 %d 篇候选",
                        client.provider_label,
                        client.model,
                        len(candidates),
                    )
                    ai_provider = client.provider_label
                    ai_model = client.model
                    ai_errors.extend(
                        judge_candidates(
                            client,
                            candidates,
                            profile_summary,
                            config.ai.language,
                            config.ai.batch_size,
                            config.screening.daily_limit,
                        )
                    )
                    ai_was_used = any(item.ai_score is not None for item in candidates)
            except Exception as error:
                message = f"AI 服务整体失败，使用机器评分：{error}"
                LOGGER.exception(message)
                ai_errors.append(message)
        elif not candidates:
            LOGGER.info("[4/6] 无机器候选，跳过 AI 复评")
        else:
            LOGGER.info("[4/6] AI 未启用，保留机器评分")

        selected = finalize_ranked(candidates, config.screening, ai_was_used)
        archive.write_scored("ai_candidates.json", candidates)
        archive.write_scored("selected.json", selected)
        LOGGER.info("[5/6] 生成审核页和邮件：最终选择 %d 篇", len(selected))
        rendered = render_digest(
            config.email,
            selected,
            candidates,
            profile_summary,
            ai_provider,
            ai_model,
            run_at,
        )
        archive.write_text("email.html", rendered.html)
        archive.write_text("email.txt", rendered.text)
        archive.write_text(
            "review.html",
            render_review(
                selected,
                candidates,
                profile_summary,
                run_at,
                source_errors,
                profile_errors + ai_errors,
            ),
        )

        should_send = (
            allow_send
            and not dry_run
            and config.email.enabled
            and (bool(selected) or config.email.send_empty)
        )
        email_sent = False
        if should_send:
            LOGGER.info("[6/6] 正在通过 SMTP 发送邮件")
            send_digest(config.email, rendered)
            email_sent = True
            state.mark_success(selected, advance_cursor=not source_errors)
        elif not selected and not dry_run and not source_errors:
            # A successful empty run advances the overlap cursor without changing sent history.
            state.mark_success([])
        else:
            LOGGER.info("[6/6] 仅生成结果，不发送邮件")

        manifest.update(
            {
                "status": "success",
                "completed_at": iso_z(),
                "profile_refreshed": refreshed,
                "window": {"since": iso_z(since), "until": iso_z(run_at)},
                "counts": {
                    "fetched": len(papers),
                    "ai_candidates": len(candidates),
                    "selected": len(selected),
                },
                "email_sent": email_sent,
                "ai": {"provider": ai_provider, "model": ai_model, "used": ai_was_used},
                "source_errors": source_errors,
                "abstract_enrichment": enrichment.to_dict(),
                "ai_errors": profile_errors + ai_errors,
            }
        )
        archive.write_json("manifest.json", manifest)
        prune_runs(config.storage.root, config.storage.keep_runs_days)
        LOGGER.info(
            "Zotero Radar 运行完成：抓取 %d、AI 候选 %d、最终 %d，耗时 %.1f 秒",
            len(papers),
            len(candidates),
            len(selected),
            perf_counter() - pipeline_started,
        )
        return RunResult(
            status="success",
            run_dir=archive.path,
            fetched_count=len(papers),
            candidate_count=len(candidates),
            selected_count=len(selected),
            email_sent=email_sent,
            profile_refreshed=refreshed,
        )
    except Exception as error:
        manifest.update({"status": "failed", "completed_at": iso_z(), "error": str(error)})
        archive.write_json("manifest.json", manifest)
        raise
