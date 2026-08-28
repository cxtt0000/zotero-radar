from datetime import UTC, datetime

from zotero_radar.config import AIProviderConfig, EmailConfig
from zotero_radar.emailer import render_digest, render_review
from zotero_radar.llm import (
    OpenAICompatibleClient,
    enrich_profile_summary,
    judge_candidates,
    parse_json_object,
)
from zotero_radar.models import Paper, ScoredPaper


class FakeLLM:
    provider_label = "fake"
    model = "fake-model"

    def complete(self, system: str, user: str, **kwargs) -> str:
        fingerprint = "doi:10.1/test"
        return (
            '{"papers":[{"id":"' + fingerprint + '","relevance":88,"novelty":70,'
            '"evidence_confidence":95,'
            '"summary":"一句话总结","reason":"匹配医学图像兴趣",'
            '"decision":"recommend"}]}'
        )


class GlobalReviewLLM:
    provider_label = "fake"
    model = "fake-model"

    def __init__(self):
        self.users = []

    def complete(self, system: str, user: str, **kwargs) -> str:
        import json

        payload = json.loads(user)
        self.users.append((kwargs.get("schema_name"), payload))
        papers = []
        for index, paper in enumerate(payload["papers"]):
            papers.append(
                {
                    "id": paper["id"],
                    "relevance": 91 - index * 25,
                    "novelty": 70,
                    "evidence_confidence": 92 if paper.get("abstract_available", True) else 45,
                    "summary": "批次摘要",
                    "reason": "全局比较后的具体理由",
                    "decision": "recommend" if index == 0 else "maybe",
                }
            )
        return json.dumps({"papers": papers}, ensure_ascii=False)


class RecordingHTTP:
    def __init__(self, response):
        self.response = response
        self.body = None

    def request_json(self, method, url, *, json_body=None, **kwargs):
        self.body = json_body
        return self.response


class FakeProfileLLM:
    def __init__(self):
        self.usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
        self.provider_label = "fake"
        self.model = "fake-model"
        self.provider = AIProviderConfig(name="fake")
        self.batch_calls = 0
        self.synthesis_calls = 0

    def complete(self, system: str, user: str, **kwargs) -> str:
        if kwargs.get("schema_name") == "profile_batch_evidence":
            self.batch_calls += 1
            return """{
              "batch_summary": "受限水和机器学习势",
              "stable_topics": ["受限水与界面输运"],
              "recent_signals": ["机器学习原子势"],
              "material_systems": ["石墨烯纳米通道"],
              "mechanisms": ["界面摩擦"],
              "methods": ["分子动力学"],
              "ai_methods": ["机器学习势"],
              "low_confidence_signals": []
            }"""
        self.synthesis_calls += 1
        return """{
            "summary": "关注受限水、离子输运和机器学习势。",
            "recent_summary": "近期加强带电体系机器学习势。",
            "stable_core": ["受限水与界面输运"],
            "recent_focus": ["机器学习原子势"],
            "material_systems": ["石墨烯纳米通道"],
            "mechanisms": ["界面摩擦"],
            "research_questions": ["纳米限域如何改变摩擦和输运"],
            "methods": ["分子动力学"],
            "ai_methods": ["机器学习势"],
            "low_confidence_notes": []
          }"""


def _candidate() -> ScoredPaper:
    return ScoredPaper(
        paper=Paper(
            id="p1",
            title="A useful paper",
            abstract="A complete abstract about medical imaging.",
            authors=["Ada Lovelace", "Alan Turing"],
            journal="Journal",
            published_at="2026-08-26",
            doi="10.1/test",
            url="https://example.org/paper",
        ),
        machine_score=0.72,
        score_parts={"library_neighbors": 0.8, "long_term": 0.7, "recent": 0.6},
        final_score=79.2,
        selected=True,
    )


def test_parse_json_object_accepts_fenced_output():
    parsed = parse_json_object("```json\n{\"ok\": true}\n```")
    assert parsed == {"ok": True}


def test_ai_judgement_updates_candidate():
    item = _candidate()
    errors = judge_candidates(FakeLLM(), [item], "医学图像画像", "zh-CN", 8)
    assert errors == []
    assert item.ai_score == 88
    assert item.decision == "recommend"
    assert item.summary == "一句话总结"


def test_ai_judgement_uses_structured_profile_and_global_review():
    first = _candidate()
    second = _candidate()
    second.paper.id = "p2"
    second.paper.doi = "10.1/second"
    client = GlobalReviewLLM()
    profile = {
        "summary": "长期关注受限水。",
        "ai_profile": {
            "recent_summary": "近期关注恒电势机器学习势。",
            "stable_core": ["埃尺度限域输运"],
            "recent_focus": ["长程静电"],
            "methods": ["分子动力学"],
        },
    }

    errors = judge_candidates(client, [first, second], profile, "zh-CN", 8, 1)

    assert errors == []
    assert first.ai_score == 91
    assert second.ai_score == 66
    assert first.reason == "全局比较后的具体理由"
    batch_payload = client.users[0][1]
    assert batch_payload["profile"]["recent_focus"] == ["长程静电"]
    assert client.users[-1][0] == "global_candidate_review"


def test_ai_profile_is_structured_and_uses_full_library():
    output, diagnostics = enrich_profile_summary(
        FakeProfileLLM(),
        {
            "item_count": 867,
            "abstract_count": 805,
            "top_terms": ["water", "ion transport"],
            "themes": [{"name": "water / transport", "items": 200}],
            "recent_terms": ["machine learning"],
            "journal_preferences": [],
        },
        [
            {
                "title": "Confined water",
                "abstract": "Water in graphene.",
                "added_at": "2026-08-01T00:00:00Z",
            }
        ],
        "zh-CN",
        50,
    )

    assert output["summary"].startswith("关注受限水")
    assert output["material_systems"] == ["石墨烯纳米通道"]
    assert "机器学习势" in output["ai_methods"]
    assert diagnostics["strategy"] == "full_library_map_reduce"
    assert diagnostics["document_count"] == 1


def test_ai_profile_reuses_completed_map_batches(tmp_path):
    cache_path = tmp_path / "ai-map.json"
    summary = {"source_fingerprint": "library-v1", "item_count": 2}
    papers = [
        {"id": "a", "title": "A", "added_at": "2026-01-01T00:00:00Z"},
        {"id": "b", "title": "B", "added_at": "2026-02-01T00:00:00Z"},
    ]
    first = FakeProfileLLM()
    enrich_profile_summary(first, summary, papers, "zh-CN", 50, cache_path)
    assert first.batch_calls == 1
    assert cache_path.exists()

    second = FakeProfileLLM()
    _, diagnostics = enrich_profile_summary(second, summary, papers, "zh-CN", 50, cache_path)
    assert second.batch_calls == 0
    assert second.synthesis_calls == 1
    assert diagnostics["reused_batches"] == 1
    assert diagnostics["newly_completed_batches"] == 0


def test_responses_prefers_final_message_over_reasoning_text():
    client = OpenAICompatibleClient(
        AIProviderConfig(
            name="deepseek",
            api_key="x",
            model="deepseek-v4-flash",
            api_mode="responses",
            structured_output="json_schema",
        )
    )
    client.http = RecordingHTTP(
        {
            "output": [
                {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "分析"}]},
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"ok":true}'}],
                },
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        }
    )

    assert client.complete("system", "user") == '{"ok":true}'
    assert client.usage["total_tokens"] == 15


def test_per_call_generation_params_override_provider_defaults():
    client = OpenAICompatibleClient(
        AIProviderConfig(
            name="deepseek",
            api_key="x",
            model="deepseek-v4-flash",
            api_mode="responses",
            generation_params={"reasoning": {"effort": "high"}},
        )
    )
    http = RecordingHTTP({"output_text": '{"ok":true}'})
    client.http = http
    client.complete(
        "system",
        "user",
        generation_params_override={"reasoning": {"effort": "low"}},
    )
    assert http.body["reasoning"] == {"effort": "low"}


def test_official_openai_structured_output_shapes_are_supported():
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    chat = OpenAICompatibleClient(
        AIProviderConfig(
            name="openai",
            api_key="x",
            model="model",
            api_mode="chat_completions",
            structured_output="json_schema",
        )
    )
    chat_http = RecordingHTTP({"choices": [{"message": {"content": '{"ok":true}'}}]})
    chat.http = chat_http
    assert chat.complete("system", "user", schema_name="answer", schema=schema) == '{"ok":true}'
    assert chat_http.body["response_format"]["json_schema"]["schema"] == schema

    responses = OpenAICompatibleClient(
        AIProviderConfig(
            name="openai",
            api_key="x",
            model="model",
            api_mode="responses",
            structured_output="json_schema",
        )
    )
    responses_http = RecordingHTTP({"output_text": '{"ok":true}'})
    responses.http = responses_http
    assert responses.complete("system", "user", schema_name="answer", schema=schema) == '{"ok":true}'
    assert responses_http.body["text"]["format"]["schema"] == schema


def test_email_and_review_render():
    item = _candidate()
    item.ai_score = 88
    item.reason = "匹配医学图像兴趣"
    item.summary = "一句话总结"
    profile = {
        "summary": "关注医学影像与机器学习。" + "完整画像内容" * 80 + "画像结尾标记。",
        "ai_profile": {"recent_summary": "近期关注多模态基础模型。"},
        "item_count": 100,
        "abstract_count": 90,
        "generated_at": "2026-08-20T00:00:00Z",
        "downweighted_outliers": 3,
        "recent_item_count": 20,
    }
    email = render_digest(
        EmailConfig(enabled=False),
        [item],
        [item],
        profile,
        "fake",
        "fake-model",
        datetime(2026, 8, 26, tzinfo=UTC),
    )
    assert "A useful paper" in email.html
    assert "画像结尾标记" in email.html
    assert "近期关注多模态基础模型" in email.html
    assert ">01<" in email.html
    assert "Ada Lovelace, Alan Turing" in email.html
    assert "发表日期" in email.html
    assert "2026-08-26" in email.html
    assert "综合 79.2" in email.html
    assert 'max-width:920px' in email.html
    assert 'font-size:22px' in email.html
    assert 'font-size:16px' in email.html
    assert "画像结尾标记" in email.text
    assert "fake-model" in email.html
    assert "每日文献雷达" in email.subject
    review = render_review([item], [item], profile, datetime.now(UTC), [], [])
    assert "审核台" in review
    assert "已选择" in review
