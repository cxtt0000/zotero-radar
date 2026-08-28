from __future__ import annotations

import ast
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    pass


ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
ENV_KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _load_secrets_file(path: Path) -> dict[str, str]:
    """Load a small dotenv-style file without overriding real environment variables."""
    if not path.exists():
        return {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as error:
        raise ConfigError(f"无法读取密钥文件 {path}：{error}") from error

    secrets: dict[str, str] = {}
    for line_number, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ConfigError(f"密钥文件 {path} 第 {line_number} 行缺少等号")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not ENV_KEY_PATTERN.fullmatch(key):
            raise ConfigError(f"密钥文件 {path} 第 {line_number} 行的变量名无效：{key}")
        if value[:1] in {"'", '"'}:
            if len(value) < 2 or value[-1] != value[0]:
                raise ConfigError(f"密钥文件 {path} 第 {line_number} 行的引号不匹配")
            try:
                parsed = ast.literal_eval(value)
            except (SyntaxError, ValueError) as error:
                raise ConfigError(f"密钥文件 {path} 第 {line_number} 行无法解析") from error
            if not isinstance(parsed, str):
                raise ConfigError(f"密钥文件 {path} 第 {line_number} 行必须是字符串")
            value = parsed
        secrets[key] = value
    return secrets


def _expand_env(value: Any, environment: Mapping[str, str] | None = None) -> Any:
    environment = os.environ if environment is None else environment
    if isinstance(value, str):
        return ENV_PATTERN.sub(
            lambda m: environment.get(m.group(1), m.group(2) or ""), value
        )
    if isinstance(value, list):
        return [_expand_env(item, environment) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env(item, environment) for key, item in value.items()}
    return value


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"配置项 {name} 必须是对象")
    return value


@dataclass(slots=True)
class ZoteroConfig:
    library_id: str = ""
    library_type: str = "user"
    api_key: str = ""
    include_collections: list[str] = field(default_factory=list)
    exclude_collections: list[str] = field(default_factory=list)
    item_types: list[str] = field(
        default_factory=lambda: ["journalArticle", "conferencePaper", "preprint", "report", "thesis"]
    )


@dataclass(slots=True)
class ProfileConfig:
    refresh_days: int = 14
    recent_days: int = 120
    recent_weight: float = 0.30
    outlier_floor: float = 0.15
    outlier_quantile: float = 0.05
    max_features: int = 12000
    svd_dimensions: int = 128
    clusters: int = 6
    ai_summary: bool = True
    ai_profile_batch_size: int = 50


@dataclass(slots=True)
class JournalConfig:
    name: str
    issn: str = ""
    providers: list[str] = field(default_factory=list)
    enabled: bool = True
    quality_score: float = 0.5


@dataclass(slots=True)
class SourcesConfig:
    lookback_days: int = 3
    overlap_hours: int = 24
    per_journal_limit: int = 200
    providers: list[str] = field(default_factory=lambda: ["crossref", "openalex"])
    request_email: str = ""
    openalex_api_key: str = ""
    enrich_missing_abstracts: bool = True
    semantic_scholar_api_key: str = ""
    abstract_negative_cache_days: int = 7
    publisher_fallback: bool = True
    publisher_requests_per_run: int = 300
    publisher_workers: int = 4
    journals: list[JournalConfig] = field(default_factory=list)


@dataclass(slots=True)
class ScreeningConfig:
    machine_candidate_limit: int = 40
    machine_max_per_journal: int = 12
    daily_limit: int = 10
    min_machine_score: float = 0.08
    min_final_score: float = 45.0
    machine_weight: float = 0.35
    ai_weight: float = 0.65
    max_per_journal: int = 4
    library_neighbor_count: int = 20


@dataclass(slots=True)
class AIProviderConfig:
    name: str
    type: str = "openai_compatible"
    api_mode: str = "chat_completions"
    structured_output: str = "json_object"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = ""
    timeout_seconds: float = 90
    max_retries: int = 3
    extra_headers: dict[str, str] = field(default_factory=dict)
    generation_params: dict[str, Any] = field(default_factory=dict)
    profile_map_generation_params: dict[str, Any] = field(default_factory=dict)
    profile_synthesis_generation_params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AIConfig:
    enabled: bool = True
    active_provider: str = "openai"
    language: str = "zh-CN"
    batch_size: int = 8
    providers: dict[str, AIProviderConfig] = field(default_factory=dict)

    @property
    def active(self) -> AIProviderConfig | None:
        return self.providers.get(self.active_provider)


@dataclass(slots=True)
class EmailConfig:
    enabled: bool = True
    sender: str = ""
    sender_name: str = "Zotero Radar"
    recipients: list[str] = field(default_factory=list)
    subject_prefix: str = "每日文献雷达"
    smtp_host: str = ""
    smtp_port: int = 465
    security: str = "ssl"
    password: str = ""
    send_empty: bool = False


@dataclass(slots=True)
class StorageConfig:
    root: Path = Path("data")
    keep_runs_days: int = 90
    sent_history_days: int = 365


@dataclass(slots=True)
class AppConfig:
    path: Path
    zotero: ZoteroConfig
    profile: ProfileConfig
    sources: SourcesConfig
    screening: ScreeningConfig
    ai: AIConfig
    email: EmailConfig
    storage: StorageConfig

    def validate(self, command: str = "run") -> None:
        errors: list[str] = []
        if command in {"run", "profile", "doctor"}:
            if not self.zotero.library_id:
                errors.append("缺少 zotero.library_id / ZOTERO_USER_ID")
            if not self.zotero.api_key:
                errors.append("缺少 zotero.api_key / ZOTERO_API_KEY")
            if self.zotero.library_type not in {"user", "group"}:
                errors.append("zotero.library_type 只能是 user 或 group")
        if self.ai.enabled:
            provider = self.ai.active
            if provider is None:
                errors.append(f"找不到 AI provider: {self.ai.active_provider}")
            elif command in {"run", "profile", "screen", "doctor"}:
                if not provider.api_key:
                    errors.append(f"AI provider {provider.name} 缺少 api_key")
                if not provider.model:
                    errors.append(f"AI provider {provider.name} 缺少 model")
                if provider.api_mode not in {"chat_completions", "responses"}:
                    errors.append(f"AI provider {provider.name} 的 api_mode 不受支持")
                if provider.structured_output not in {"json_schema", "json_object", "none"}:
                    errors.append(f"AI provider {provider.name} 的 structured_output 不受支持")
        if command in {"run", "send", "doctor"} and self.email.enabled:
            if not self.email.sender or not self.email.password:
                errors.append("邮件已启用，但 sender 或 password 为空")
            if not self.email.recipients:
                errors.append("邮件已启用，但 recipients 为空")
            if not self.email.smtp_host:
                errors.append("邮件已启用，但 smtp_host 为空")
            if self.email.security not in {"ssl", "starttls", "plain"}:
                errors.append("email.security 只能是 ssl、starttls 或 plain")
        if abs(self.screening.machine_weight + self.screening.ai_weight - 1) > 0.001:
            errors.append("screening.machine_weight 与 ai_weight 之和必须为 1")
        if self.profile.refresh_days < 1 or self.profile.recent_days < 1:
            errors.append("profile.refresh_days 与 recent_days 必须大于 0")
        if self.profile.ai_profile_batch_size < 5:
            errors.append("profile.ai_profile_batch_size 必须至少为 5")
        if not 0 <= self.profile.recent_weight <= 2:
            errors.append("profile.recent_weight 必须在 0–2 之间")
        if not 0 <= self.profile.outlier_floor <= 1:
            errors.append("profile.outlier_floor 必须在 0–1 之间")
        if not 0 < self.profile.outlier_quantile <= 0.25:
            errors.append("profile.outlier_quantile 必须在 0–0.25 之间")
        if self.screening.machine_candidate_limit < 1 or self.screening.daily_limit < 1:
            errors.append("候选数量和每日推送数量必须大于 0")
        if self.screening.daily_limit > self.screening.machine_candidate_limit:
            errors.append("daily_limit 不能大于 machine_candidate_limit")
        if self.ai.batch_size < 1:
            errors.append("ai.batch_size 必须大于 0")
        if not 0 <= self.screening.min_machine_score <= 1:
            errors.append("screening.min_machine_score 必须在 0–1 之间")
        if not 0 <= self.screening.min_final_score <= 100:
            errors.append("screening.min_final_score 必须在 0–100 之间")
        if self.screening.max_per_journal < 1 or self.screening.machine_max_per_journal < 1:
            errors.append("screening.max_per_journal 与 machine_max_per_journal 必须大于 0")
        if self.sources.lookback_days < 1 or self.sources.per_journal_limit < 1:
            errors.append("sources.lookback_days 与 per_journal_limit 必须大于 0")
        if self.sources.abstract_negative_cache_days < 1:
            errors.append("sources.abstract_negative_cache_days 必须大于 0")
        if self.sources.publisher_requests_per_run < 0:
            errors.append("sources.publisher_requests_per_run 不能小于 0")
        if not 1 <= self.sources.publisher_workers <= 16:
            errors.append("sources.publisher_workers 必须在 1–16 之间")
        if not 1 <= self.email.smtp_port <= 65535:
            errors.append("email.smtp_port 必须在 1–65535 之间")
        known_sources = {"crossref", "openalex", "europe_pmc"}
        for journal in self.sources.journals:
            if not 0 <= journal.quality_score <= 1:
                errors.append(f"期刊 {journal.name} 的 quality_score 必须在 0–1 之间")
            unknown = set(journal.providers or self.sources.providers) - known_sources
            if unknown:
                errors.append(f"期刊 {journal.name} 使用了未知来源：{', '.join(sorted(unknown))}")
        if errors:
            raise ConfigError("配置检查失败：\n- " + "\n- ".join(errors))


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    if not config_path.exists():
        raise ConfigError(f"配置文件不存在：{config_path}")
    secrets = _load_secrets_file(config_path.parent / "secrets.env")
    environment = {**secrets, **os.environ}
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ConfigError(f"YAML 无法解析：{error}") from error
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是对象")
    data = _expand_env(raw, environment)

    try:
        zotero = ZoteroConfig(**_section(data, "zotero"))
        profile = ProfileConfig(**_section(data, "profile"))

        sources_data = _section(data, "sources").copy()
        journals_raw = sources_data.pop("journals", []) or []
        journals = [JournalConfig(**item) for item in journals_raw]
        sources = SourcesConfig(journals=journals, **sources_data)

        screening = ScreeningConfig(**_section(data, "screening"))

        ai_data = _section(data, "ai").copy()
        providers_raw = ai_data.pop("providers", {}) or {}
        providers = {
            name: AIProviderConfig(name=name, **provider_data)
            for name, provider_data in providers_raw.items()
        }
        ai = AIConfig(providers=providers, **ai_data)

        email = EmailConfig(**_section(data, "email"))
    except TypeError as error:
        raise ConfigError(f"配置字段错误：{error}") from error
    if isinstance(email.recipients, str):
        email.recipients = [email.recipients]
    email.recipients = [recipient for recipient in email.recipients if recipient]
    storage_data = _section(data, "storage").copy()
    root_value = Path(storage_data.pop("root", "./data"))
    root = root_value if root_value.is_absolute() else (config_path.parent / root_value).resolve()
    try:
        storage = StorageConfig(root=root, **storage_data)
    except TypeError as error:
        raise ConfigError(f"storage 配置字段错误：{error}") from error
    return AppConfig(
        path=config_path,
        zotero=zotero,
        profile=profile,
        sources=sources,
        screening=screening,
        ai=ai,
        email=email,
        storage=storage,
    )
