from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..config import JournalConfig, SourcesConfig
from ..models import Paper


class LiteratureSource(ABC):
    name: str

    def __init__(self, config: SourcesConfig) -> None:
        self.config = config

    @abstractmethod
    def fetch(self, journal: JournalConfig, since: datetime, until: datetime) -> list[Paper]:
        raise NotImplementedError

