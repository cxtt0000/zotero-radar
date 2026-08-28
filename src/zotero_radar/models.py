from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


@dataclass(slots=True)
class Paper:
    id: str
    title: str
    abstract: str = ""
    authors: list[str] = field(default_factory=list)
    journal: str = ""
    issn: list[str] = field(default_factory=list)
    published_at: str = ""
    added_at: str = ""
    doi: str = ""
    url: str = ""
    source: str = ""
    source_id: str = ""
    item_type: str = "journalArticle"
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.title = _clean(self.title)
        self.abstract = _clean(self.abstract)
        self.journal = _clean(self.journal)
        self.doi = re.sub(
            r"^(?:(?:https?://(?:dx\.)?doi\.org/)|doi:\s*)+",
            "",
            _clean(self.doi),
            flags=re.IGNORECASE,
        ).lower()
        self.url = _clean(self.url)
        self.authors = [_clean(a) for a in self.authors if _clean(a)]
        self.issn = list(dict.fromkeys(_clean(i).upper() for i in self.issn if _clean(i)))

    @property
    def fingerprint(self) -> str:
        if self.doi:
            return f"doi:{self.doi}"
        normalized = unicodedata.normalize("NFKC", self.title).casefold()
        normalized = re.sub(r"[^\w]+", "", normalized, flags=re.UNICODE)
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
        return f"title:{digest}"

    @property
    def text(self) -> str:
        parts = [
            self.title,
            self.title,
            self.abstract,
            self.journal,
            " ".join(self.authors),
            " ".join(self.tags),
        ]
        return "\n".join(part for part in parts if part)

    @property
    def semantic_text(self) -> str:
        """Topic-only text; authors and journal are scored through separate signals."""
        parts = [self.title, self.title, self.abstract, " ".join(self.tags)]
        return "\n".join(part for part in parts if part)

    @property
    def best_url(self) -> str:
        if self.url:
            return self.url
        if self.doi:
            return f"https://doi.org/{self.doi}"
        return ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Paper:
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in data.items() if key in allowed})


@dataclass(slots=True)
class ScoredPaper:
    paper: Paper
    machine_score: float
    score_parts: dict[str, float] = field(default_factory=dict)
    ai_score: float | None = None
    novelty_score: float | None = None
    evidence_confidence: float | None = None
    final_score: float | None = None
    summary: str = ""
    reason: str = ""
    decision: str = ""
    selected: bool = False

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["paper"] = self.paper.to_dict()
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScoredPaper:
        copied = dict(data)
        copied["paper"] = Paper.from_dict(copied["paper"])
        return cls(**copied)
