from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from .config import AIConfig, AIProviderConfig
from .http import RetryClient
from .models import ScoredPaper
from .utils import atomic_write_json, clip_text, iso_z, read_json

LOGGER = logging.getLogger("zotero_radar.llm")


class LLMError(RuntimeError):
    pass


class OpenAICompatibleClient:
    def __init__(self, provider: AIProviderConfig) -> None:
        self.provider = provider
        headers = {"Authorization": f"Bearer {provider.api_key}", **provider.extra_headers}
        self.http = RetryClient(
            timeout=provider.timeout_seconds,
            max_retries=provider.max_retries,
            headers=headers,
        )
        self.usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    @property
    def provider_label(self) -> str:
        return self.provider.name

    @property
    def model(self) -> str:
        return self.provider.model

    def complete(
        self,
        system: str,
        user: str,
        *,
        schema_name: str = "zotero_radar_result",
        schema: dict[str, Any] | None = None,
        generation_params_override: dict[str, Any] | None = None,
    ) -> str:
        mode = self.provider.api_mode
        base = self.provider.base_url.rstrip("/")
        if mode == "chat_completions":
            payload = {
                "model": self.provider.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            payload.update(self.provider.generation_params)
            payload.update(generation_params_override or {})
            output_format = self._output_format(schema_name, schema, chat=True)
            if output_format:
                payload["response_format"] = output_format
            response = self.http.request_json("POST", f"{base}/chat/completions", json_body=payload)
            self._record_usage(response)
            try:
                return response["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as error:
                raise LLMError("Chat Completions 返回结构无法识别") from error
        if mode == "responses":
            payload = {
                "model": self.provider.model,
                "instructions": system,
                "input": user,
            }
            payload.update(self.provider.generation_params)
            payload.update(generation_params_override or {})
            output_format = self._output_format(schema_name, schema, chat=False)
            if output_format:
                payload["text"] = {"format": output_format}
            response = self.http.request_json("POST", f"{base}/responses", json_body=payload)
            self._record_usage(response)
            if response.get("output_text"):
                return response["output_text"]
            # Responses may put a reasoning item before the final message. Never parse
            # reasoning text as structured output; prefer message/output_text explicitly.
            for block in response.get("output", []):
                if block.get("type") != "message":
                    continue
                for content in block.get("content", []):
                    if content.get("type") in {"output_text", "text"} and content.get("text"):
                        return content["text"]
            for block in response.get("output", []):
                if block.get("type") == "reasoning":
                    continue
                for content in block.get("content", []):
                    if content.get("type") in {"output_text", "text"} and content.get("text"):
                        return content["text"]
            block_types = [str(block.get("type", "unknown")) for block in response.get("output", [])]
            raise LLMError(f"Responses API 返回结构无法识别；output types={block_types}")
        raise LLMError(f"不支持的 AI api_mode：{mode}")

    def _record_usage(self, response: dict[str, Any]) -> None:
        usage = response.get("usage") or {}
        input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
        output_tokens = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
        total_tokens = usage.get("total_tokens", input_tokens + output_tokens) or 0
        self.usage["input_tokens"] += int(input_tokens)
        self.usage["output_tokens"] += int(output_tokens)
        self.usage["total_tokens"] += int(total_tokens)

    def _output_format(
        self, schema_name: str, schema: dict[str, Any] | None, *, chat: bool
    ) -> dict[str, Any] | None:
        mode = self.provider.structured_output
        if mode == "none":
            return None
        if mode == "json_object" or schema is None:
            return {"type": "json_object"}
        definition = {"name": schema_name, "strict": True, "schema": schema}
        if chat:
            return {"type": "json_schema", "json_schema": definition}
        return {"type": "json_schema", **definition}


def make_client(config: AIConfig) -> OpenAICompatibleClient | None:
    if not config.enabled:
        return None
    provider = config.active
    if provider is None:
        raise LLMError(f"找不到 AI provider：{config.active_provider}")
    if provider.type != "openai_compatible":
        raise LLMError(f"不支持的 AI provider 类型：{provider.type}")
    return OpenAICompatibleClient(provider)


def enrich_profile_summary(
    client: OpenAICompatibleClient,
    summary: dict[str, Any],
    library_papers: list[dict[str, Any]],
    language: str,
    batch_size: int,
    cache_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not library_papers:
        raise LLMError("全库 AI 画像缺少文献输入；请强制重建本地画像")
    ordered = sorted(
        library_papers,
        key=lambda paper: (str(paper.get("added_at", "")), str(paper.get("id", ""))),
    )
    actual_batch_size = max(5, batch_size)
    total_batches = (len(ordered) + actual_batch_size - 1) // actual_batch_size
    cache_identity = {
        "version": 1,
        "prompt_version": 2,
        "source_fingerprint": summary.get("source_fingerprint", ""),
        "provider": getattr(client, "provider_label", "unknown"),
        "model": getattr(client, "model", "unknown"),
        "document_count": len(ordered),
        "batch_size": actual_batch_size,
        "total_batches": total_batches,
    }
    cache = read_json(cache_path, {}) if cache_path else {}
    if not isinstance(cache, dict) or any(
        cache.get(key) != value for key, value in cache_identity.items()
    ):
        cache = {**cache_identity, "status": "partial", "evidence_batches": []}
    cached_evidence = {
        int(item["batch_number"]): item
        for item in cache.get("evidence_batches", [])
        if isinstance(item, dict) and str(item.get("batch_number", "")).isdigit()
    }
    evidence_batches: list[dict[str, Any]] = []
    batch_errors: list[str] = []
    reused_batches = 0
    newly_completed_batches = 0
    for batch_number, start in enumerate(range(0, len(ordered), actual_batch_size), 1):
        batch = ordered[start : start + actual_batch_size]
        if batch_number in cached_evidence:
            evidence_batches.append(cached_evidence[batch_number])
            reused_batches += 1
            LOGGER.info(
                "全库 AI 画像：复用第 %d/%d 批缓存（累计覆盖 %d/%d）",
                batch_number,
                total_batches,
                min(start + len(batch), len(ordered)),
                len(ordered),
            )
            continue
        LOGGER.info(
            "全库 AI 画像：归纳第 %d/%d 批（%d 篇，累计覆盖 %d/%d）",
            batch_number,
            total_batches,
            len(batch),
            min(start + len(batch), len(ordered)),
            len(ordered),
        )
        try:
            evidence = _summarize_profile_batch(
                client, batch, language, batch_number, total_batches
            )
            evidence["batch_number"] = batch_number
            evidence["paper_count"] = len(batch)
            evidence_batches.append(evidence)
            cached_evidence[batch_number] = evidence
            newly_completed_batches += 1
            if cache_path:
                cache.update(
                    {
                        **cache_identity,
                        "status": "partial",
                        "updated_at": iso_z(),
                        "evidence_batches": [
                            cached_evidence[number] for number in sorted(cached_evidence)
                        ],
                    }
                )
                atomic_write_json(cache_path, cache)
        except Exception as error:  # noqa: BLE001 - one batch must not discard all evidence
            message = f"第 {batch_number}/{total_batches} 批失败：{error}"
            LOGGER.error("全库 AI 画像：%s", message)
            batch_errors.append(message)
    if not evidence_batches:
        raise LLMError("全库 AI 画像的所有分批归纳均失败")

    LOGGER.info(
        "全库 AI 画像：%d/%d 批归纳成功，开始综合稳定核心与近期变化",
        len(evidence_batches),
        total_batches,
    )
    system = (
        "你是严谨的科研兴趣画像分析器。输入覆盖用户全部文献：本地全库统计、每一批文献的结构化证据和近期文献。"
        "请综合跨批重复信号，而不是机械拼接。必须细分材料体系、界面/输运机制、传统计算方法、机器学习方法和近期变化。"
        "低频但在多个批次或近期文献中有明确证据的具体机制不能被宽泛主题吞没。"
        "最终画像应抽象研究偏好，不要写成论文结果摘录：排除单篇论文的具体性能数值、实验参数、样品尺寸和案例结果。"
        "只有反复出现或本身定义研究方向的尺度概念（如埃尺度/亚纳米限域）才应保留。"
        "只能依据输入，不得虚构。必须返回符合 schema 的 JSON。"
    )
    recent_papers = sorted(
        ordered, key=lambda paper: str(paper.get("added_at", "")), reverse=True
    )[:40]
    user = json.dumps(
        {
            "task": (
                "生成可用于后续文献推荐的高精度结构化画像。summary 详细描述稳定核心，recent_summary 单独描述近期变化；"
                "需要保留埃尺度/亚纳米限域、具体二维材料、界面机制、输运对象、计算方法和 AI 方法等细粒度信息。"
            ),
            "language": language,
            "coverage": {
                "item_count": summary.get("item_count"),
                "abstract_count": summary.get("abstract_count"),
                "recent_item_count": summary.get("recent_item_count"),
                "outlier_analysis": summary.get("outlier_analysis", {}),
            },
            "long_term_terms": summary.get("top_terms", []),
            "themes": summary.get("themes", []),
            "recent_terms": summary.get("recent_terms", []),
            "journals": summary.get("journal_preferences", [])[:15],
            "batch_evidence": evidence_batches,
            "recent_papers": recent_papers,
        },
        ensure_ascii=False,
    )
    schema = _profile_schema()
    parsed = _complete_json(
        client,
        system,
        user,
        schema_name="profile_summary",
        schema=schema,
        generation_params_override=getattr(
            getattr(client, "provider", None), "profile_synthesis_generation_params", {}
        ),
    )
    value = str(parsed.get("summary", "")).strip()
    if not value:
        raise LLMError("AI 未返回画像 summary")
    output: dict[str, Any] = {
        "summary": clip_text(value, 1200),
        "recent_summary": clip_text(str(parsed.get("recent_summary", "")), 800),
    }
    for key in (
        "stable_core",
        "recent_focus",
        "material_systems",
        "mechanisms",
        "research_questions",
        "methods",
        "ai_methods",
        "low_confidence_notes",
    ):
        values = parsed.get(key, [])
        if not isinstance(values, list):
            values = []
        output[key] = [clip_text(str(item), 260) for item in values[:12] if str(item).strip()]
    usage = dict(getattr(client, "usage", {}))
    diagnostics = {
        "strategy": "full_library_map_reduce",
        "document_count": len(ordered),
        "batch_size": actual_batch_size,
        "total_batches": total_batches,
        "successful_batches": len(evidence_batches),
        "failed_batches": len(batch_errors),
        "reused_batches": reused_batches,
        "newly_completed_batches": newly_completed_batches,
        "batch_errors": batch_errors,
        "token_usage": usage,
    }
    if cache_path:
        cache.update(
            {
                **cache_identity,
                "status": "complete" if not batch_errors else "partial",
                "updated_at": iso_z(),
                "evidence_batches": [
                    cached_evidence[number] for number in sorted(cached_evidence)
                ],
            }
        )
        atomic_write_json(cache_path, cache)
    return output, diagnostics


def _summarize_profile_batch(
    client: OpenAICompatibleClient,
    papers: list[dict[str, Any]],
    language: str,
    batch_number: int,
    total_batches: int,
) -> dict[str, Any]:
    system = (
        "你是科研文献证据抽取器。只分析当前批文献，提取具体、可复核的兴趣信号。"
        "不要输出 the、study、materials 等空泛词；保留具体材料、尺度、物理机制、计算方法和机器学习技术。"
        "不要把单篇论文的性能数字、实验参数、样品尺寸或具体案例结果当作兴趣信号；"
        "将其抽象为对应的研究问题或机制。只有反复出现或定义方向的尺度概念才可保留。"
        "added_at 较新的信号放入 recent_signals。必须返回符合 schema 的 JSON。"
    )
    user = json.dumps(
        {
            "language": language,
            "batch": f"{batch_number}/{total_batches}",
            "papers": papers,
            "task": "归纳本批反复或明确出现的研究兴趣证据；偶发且无法归类的内容放入 low_confidence_signals。",
        },
        ensure_ascii=False,
    )
    return _complete_json(
        client,
        system,
        user,
        schema_name="profile_batch_evidence",
        schema=_profile_evidence_schema(),
        generation_params_override=getattr(
            getattr(client, "provider", None), "profile_map_generation_params", {}
        ),
    )


def _complete_json(
    client: OpenAICompatibleClient,
    system: str,
    user: str,
    *,
    schema_name: str,
    schema: dict[str, Any],
    generation_params_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(1, 3):
        try:
            return parse_json_object(
                client.complete(
                    system,
                    user,
                    schema_name=schema_name,
                    schema=schema,
                    generation_params_override=generation_params_override,
                )
            )
        except Exception as error:  # noqa: BLE001 - retry malformed provider output once
            last_error = error
            if attempt == 1:
                LOGGER.warning("AI 结构化输出解析失败，将重试一次：%s", error)
                user += "\n前一次返回无法解析。请严格只返回 schema 要求的 JSON 对象。"
    raise LLMError(f"AI 连续两次未返回可解析 JSON：{last_error}")


def _profile_evidence_schema() -> dict[str, Any]:
    fields = (
        "stable_topics",
        "recent_signals",
        "material_systems",
        "mechanisms",
        "methods",
        "ai_methods",
        "low_confidence_signals",
    )
    return {
        "type": "object",
        "properties": {
            "batch_summary": {"type": "string"},
            **{field: {"type": "array", "items": {"type": "string"}} for field in fields},
        },
        "required": ["batch_summary", *fields],
        "additionalProperties": False,
    }


def _profile_schema() -> dict[str, Any]:
    fields = (
        "stable_core",
        "recent_focus",
        "material_systems",
        "mechanisms",
        "research_questions",
        "methods",
        "ai_methods",
        "low_confidence_notes",
    )
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "recent_summary": {"type": "string"},
            **{field: {"type": "array", "items": {"type": "string"}} for field in fields},
        },
        "required": ["summary", "recent_summary", *fields],
        "additionalProperties": False,
    }


def judge_candidates(
    client: OpenAICompatibleClient,
    candidates: list[ScoredPaper],
    profile_summary: dict[str, Any] | str,
    language: str,
    batch_size: int,
    recommendation_limit: int = 10,
) -> list[str]:
    errors: list[str] = []
    profile_payload = _profile_for_judging(profile_summary)
    actual_batch_size = max(1, batch_size)
    total_batches = (len(candidates) + actual_batch_size - 1) // actual_batch_size
    for batch_number, start in enumerate(range(0, len(candidates), actual_batch_size), 1):
        batch = candidates[start : start + actual_batch_size]
        LOGGER.info(
            "AI 评审进度：第 %d/%d 批，本批 %d 篇",
            batch_number,
            total_batches,
            len(batch),
        )
        _judge_batch_resilient(client, batch, profile_payload, language, errors)
    reviewed = [item for item in candidates if item.ai_score is not None]
    if len(reviewed) > 1:
        LOGGER.info("AI 全局复核：横向比较 %d 篇已评分候选", len(reviewed))
        try:
            results = _global_review(
                client,
                reviewed,
                profile_payload,
                language,
                recommendation_limit,
            )
            _apply_global_review(reviewed, results)
        except Exception as error:
            message = f"AI 全局复核失败，保留分批评分：{error}"
            LOGGER.exception(message)
            errors.append(message)
    return errors


def _judge_batch_resilient(
    client: OpenAICompatibleClient,
    batch: list[ScoredPaper],
    profile_summary: dict[str, Any],
    language: str,
    errors: list[str],
) -> None:
    try:
        results = _judge_batch(client, batch, profile_summary, language)
        by_id = {str(item.get("id")): item for item in results}
        missing = []
        for candidate in batch:
            result = by_id.get(candidate.paper.fingerprint)
            if result is None:
                missing.append(candidate)
                continue
            candidate.ai_score = _bounded_number(result.get("relevance"), 0, 100)
            candidate.novelty_score = _bounded_number(result.get("novelty"), 0, 100)
            candidate.evidence_confidence = _bounded_number(
                result.get("evidence_confidence"), 0, 100
            )
            candidate.summary = clip_text(str(result.get("summary", "")).strip(), 450)
            candidate.reason = clip_text(str(result.get("reason", "")).strip(), 350)
            decision = str(result.get("decision", "maybe")).lower()
            candidate.decision = decision if decision in {"recommend", "maybe", "skip"} else "maybe"
        if missing:
            if len(missing) == len(batch):
                raise LLMError(f"AI 结果缺少全部 {len(missing)} 个候选")
            _judge_batch_resilient(client, missing, profile_summary, language, errors)
    except Exception as error:  # noqa: BLE001 - isolate failures down to one paper
        if len(batch) > 1:
            middle = len(batch) // 2
            _judge_batch_resilient(client, batch[:middle], profile_summary, language, errors)
            _judge_batch_resilient(client, batch[middle:], profile_summary, language, errors)
        else:
            candidate = batch[0]
            message = f"{candidate.paper.fingerprint}: {error}"
            LOGGER.error("AI 评审失败，保留机器评分：%s", message)
            errors.append(message)


def _judge_batch(
    client: OpenAICompatibleClient,
    batch: list[ScoredPaper],
    profile_summary: dict[str, Any],
    language: str,
) -> list[dict[str, Any]]:
    system = (
        "你是严格、克制的学术文献推荐评审器。依据结构化用户画像判断论文是否值得研究者当天阅读。"
        "优先识别稳定核心与近期关注的直接交叉；只有宽泛关键词重合、同属材料领域、或仅使用通用 AI/MD 方法，"
        "不能获得高分。方法论文只有直接改善用户偏好的方法瓶颈时才可高分，例如机器学习势中的长程静电、"
        "电荷平衡/极化、恒电势模拟或可扩展高精度分子模拟。期刊质量只允许作为小幅加分或同分决胜因素，"
        "绝不能挽救主题不相关的论文。machine_score 仅是召回线索，不是答案，须独立判断。"
        "relevance 评分标尺：90–100 为当前方向的必读直接命中；75–89 为强直接相关；60–74 为有用邻近；"
        "40–59 为弱相关可选；0–39 为基本不相关。recommend 通常要求 relevance>=75，maybe 为 55–74，"
        "其余为 skip；不需要凑推荐数量。novelty 表示相对画像可能带来的新信息，不等同于相关性。"
        "必须把主题相关性 relevance 与证据充分度 evidence_confidence 分开：摘要缺失不是不相关证据，"
        "不得仅因摘要缺失降低 relevance；应依据标题、期刊、关键词和作者信息估计相关性，并单独降低"
        "evidence_confidence。summary 必须忠于摘要且用一句话概括；没有摘要时明确说明且不得臆造研究结论。"
        "reason 必须指出匹配的具体画像信号，"
        "同时说明最关键的不足或距离。请在本批内部横向比较并拉开分数，只返回 JSON，保留每个输入 id。"
    )
    papers = []
    for item in batch:
        paper = item.paper
        papers.append(
            {
                "id": paper.fingerprint,
                "title": paper.title,
                "authors": paper.authors[:12],
                "journal": paper.journal,
                "journal_quality": round(
                    float(paper.extra.get("journal_quality", 0.5)) * 100, 1
                ),
                "abstract": clip_text(paper.abstract, 3500) if paper.abstract else "[摘要缺失]",
                "machine_score": round(item.machine_score * 100, 1),
                "machine_components": item.score_parts,
            }
        )
    user = json.dumps(
        {
            "language": language,
            "profile": profile_summary,
            "papers": papers,
            "required_output": {
                "papers": [
                    {
                        "id": "输入 id",
                        "relevance": "0-100",
                        "novelty": "0-100",
                        "evidence_confidence": "0-100，判断证据充分度而非相关度",
                        "summary": "简要总结",
                        "reason": "具体匹配理由",
                        "decision": "recommend|maybe|skip",
                    }
                ]
            },
        },
        ensure_ascii=False,
    )
    parsed = _complete_json(
        client,
        system,
        user,
        schema_name="paper_judgements",
        schema=_paper_judgement_schema(),
    )
    results = parsed.get("papers")
    if not isinstance(results, list):
        raise LLMError("AI 输出中 papers 不是列表")
    return [item for item in results if isinstance(item, dict)]


def _profile_for_judging(profile_summary: dict[str, Any] | str) -> dict[str, Any]:
    if isinstance(profile_summary, str):
        return {"long_term_summary": profile_summary}
    ai_profile = profile_summary.get("ai_profile")
    structured = ai_profile if isinstance(ai_profile, dict) else profile_summary
    return {
        "long_term_summary": profile_summary.get("summary", structured.get("summary", "")),
        "recent_summary": structured.get("recent_summary", ""),
        "stable_core": structured.get("stable_core", []),
        "recent_focus": structured.get("recent_focus", []),
        "material_systems": structured.get("material_systems", []),
        "mechanisms": structured.get("mechanisms", []),
        "research_questions": structured.get("research_questions", []),
        "methods": structured.get("methods", []),
        "ai_methods": structured.get("ai_methods", []),
    }


def _global_review(
    client: OpenAICompatibleClient,
    candidates: list[ScoredPaper],
    profile_summary: dict[str, Any],
    language: str,
    recommendation_limit: int,
) -> list[dict[str, Any]]:
    system = (
        "你是文献推荐终审编辑。前一阶段已逐批阅读摘要；现在必须在全部候选之间统一校准，解决不同批次"
        "分数不可比的问题。以用户稳定核心和近期关注的直接匹配为首要标准，以机制/材料/方法的具体交叉"
        "判断价值。期刊质量只能作为相关性接近时的次要决胜因素，不能提升主题不相关论文。"
        "90–100 仅给必读直接命中，75–89 为强直接相关，60–74 为有用邻近，40–59 为弱相关，0–39 为"
        "基本不相关。recommend 通常要求 relevance>=75，maybe 为 55–74，其余 skip。不要凑数，"
        "recommend 数量不得超过给定上限。摘要缺失或 evidence_confidence 较低不能单独作为降低 relevance"
        "的理由；它只表示需要打开原文确认。必须返回所有输入 id，并明显拉开优先级。只返回 JSON。"
    )
    papers = []
    for item in candidates:
        papers.append(
            {
                "id": item.paper.fingerprint,
                "title": item.paper.title,
                "journal": item.paper.journal,
                "journal_quality": round(
                    float(item.paper.extra.get("journal_quality", 0.5)) * 100, 1
                ),
                "machine_score": round(item.machine_score * 100, 1),
                "first_pass_relevance": item.ai_score,
                "first_pass_novelty": item.novelty_score,
                "evidence_confidence": item.evidence_confidence,
                "abstract_available": bool(item.paper.abstract),
                "first_pass_decision": item.decision,
                "abstract_summary": item.summary,
                "first_pass_reason": item.reason,
            }
        )
    parsed = _complete_json(
        client,
        system,
        json.dumps(
            {
                "language": language,
                "profile": profile_summary,
                "recommendation_limit": recommendation_limit,
                "papers": papers,
                "task": "横向比较全部候选，重新校准 relevance、decision 和具体理由。",
            },
            ensure_ascii=False,
        ),
        schema_name="global_candidate_review",
        schema=_global_review_schema(),
    )
    results = parsed.get("papers")
    if not isinstance(results, list):
        raise LLMError("AI 全局复核输出中 papers 不是列表")
    return [item for item in results if isinstance(item, dict)]


def _apply_global_review(
    candidates: list[ScoredPaper], results: list[dict[str, Any]]
) -> None:
    by_id = {str(item.get("id")): item for item in results}
    missing: list[str] = []
    for candidate in candidates:
        result = by_id.get(candidate.paper.fingerprint)
        if result is None:
            missing.append(candidate.paper.fingerprint)
            continue
        candidate.ai_score = _bounded_number(result.get("relevance"), 0, 100)
        candidate.evidence_confidence = _bounded_number(
            result.get("evidence_confidence"), 0, 100
        )
        reason = clip_text(str(result.get("reason", "")).strip(), 350)
        if reason:
            candidate.reason = reason
        decision = str(result.get("decision", "maybe")).lower()
        candidate.decision = decision if decision in {"recommend", "maybe", "skip"} else "maybe"
    if missing:
        raise LLMError(f"AI 全局复核缺少 {len(missing)} 个候选 id")


def _paper_judgement_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "papers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "relevance": {"type": "number", "minimum": 0, "maximum": 100},
                        "novelty": {"type": "number", "minimum": 0, "maximum": 100},
                        "evidence_confidence": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        "summary": {"type": "string"},
                        "reason": {"type": "string"},
                        "decision": {
                            "type": "string",
                            "enum": ["recommend", "maybe", "skip"],
                        },
                    },
                    "required": [
                        "id",
                        "relevance",
                        "novelty",
                        "evidence_confidence",
                        "summary",
                        "reason",
                        "decision",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["papers"],
        "additionalProperties": False,
    }


def _global_review_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "papers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "relevance": {"type": "number", "minimum": 0, "maximum": 100},
                        "evidence_confidence": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        "reason": {"type": "string"},
                        "decision": {
                            "type": "string",
                            "enum": ["recommend", "maybe", "skip"],
                        },
                    },
                    "required": [
                        "id",
                        "relevance",
                        "evidence_confidence",
                        "reason",
                        "decision",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["papers"],
        "additionalProperties": False,
    }


def parse_json_object(value: str) -> dict[str, Any]:
    cleaned = value.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        if start < 0:
            raise LLMError("AI 输出不包含 JSON 对象")
        try:
            parsed, _ = json.JSONDecoder().raw_decode(cleaned[start:])
        except json.JSONDecodeError as error:
            raise LLMError(f"AI JSON 无法解析：{error}") from error
    if not isinstance(parsed, dict):
        raise LLMError("AI 输出不是 JSON 对象")
    return parsed


def _bounded_number(value: Any, low: float, high: float) -> float:
    try:
        return round(max(low, min(float(value), high)), 1)
    except (TypeError, ValueError):
        return low
