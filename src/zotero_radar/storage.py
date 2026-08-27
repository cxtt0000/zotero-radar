from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import Paper, ScoredPaper
from .utils import atomic_write_json, iso_z, parse_datetime, read_json, utc_now


class StateStore:
    def __init__(self, root: Path, sent_history_days: int = 365) -> None:
        self.path = root / "state.json"
        self.sent_history_days = sent_history_days

    def load(self) -> dict[str, Any]:
        return read_json(self.path, {"version": 1, "sent": {}, "last_success_at": None})

    def sent_fingerprints(self) -> set[str]:
        state = self.load()
        cutoff = utc_now() - timedelta(days=self.sent_history_days)
        return {
            fingerprint
            for fingerprint, sent_at in state.get("sent", {}).items()
            if parse_datetime(sent_at) is not None and parse_datetime(sent_at) >= cutoff
        }

    def mark_success(self, selected: list[ScoredPaper], *, advance_cursor: bool = True) -> None:
        state = self.load()
        now = utc_now()
        cutoff = now - timedelta(days=self.sent_history_days)
        sent = {
            fingerprint: sent_at
            for fingerprint, sent_at in state.get("sent", {}).items()
            if parse_datetime(sent_at) is not None and parse_datetime(sent_at) >= cutoff
        }
        timestamp = iso_z(now)
        for item in selected:
            sent[item.paper.fingerprint] = timestamp
        state.update({"version": 1, "sent": sent})
        if advance_cursor:
            state["last_success_at"] = timestamp
        atomic_write_json(self.path, state)

    def last_success_at(self):
        return parse_datetime(self.load().get("last_success_at"))


class RunArchive:
    def __init__(self, root: Path) -> None:
        timestamp = utc_now().strftime("%Y-%m-%dT%H-%M-%SZ")
        self.path = root / "runs" / timestamp
        self.path.mkdir(parents=True, exist_ok=False)

    def write_json(self, name: str, value: Any) -> Path:
        path = self.path / name
        atomic_write_json(path, value)
        return path

    def write_text(self, name: str, value: str) -> Path:
        path = self.path / name
        path.write_text(value, encoding="utf-8")
        return path

    def write_papers(self, name: str, papers: list[Paper]) -> Path:
        return self.write_json(name, [paper.to_dict() for paper in papers])

    def write_scored(self, name: str, papers: list[ScoredPaper]) -> Path:
        return self.write_json(name, [paper.to_dict() for paper in papers])


def prune_runs(root: Path, keep_days: int) -> int:
    runs_root = root / "runs"
    if not runs_root.exists():
        return 0
    cutoff = utc_now() - timedelta(days=keep_days)
    removed = 0
    for path in runs_root.iterdir():
        if not path.is_dir():
            continue
        try:
            modified = datetime.strptime(path.name, "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=UTC)
        except ValueError:
            modified = parse_datetime(path.name[:10])
        if modified and modified < cutoff:
            shutil.rmtree(path)
            removed += 1
    return removed
