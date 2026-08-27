"""Perform small live requests against each public literature source."""

from datetime import timedelta

from zotero_radar.config import JournalConfig, SourcesConfig
from zotero_radar.sources import CrossrefSource, EuropePMCSource, OpenAlexSource
from zotero_radar.utils import utc_now


def main() -> None:
    until = utc_now()
    since = until - timedelta(days=30)
    config = SourcesConfig(per_journal_limit=2, request_email="")
    checks = [
        (CrossrefSource, JournalConfig(name="Nature Machine Intelligence", issn="2522-5839")),
        (OpenAlexSource, JournalConfig(name="Nature Machine Intelligence", issn="2522-5839")),
        (EuropePMCSource, JournalConfig(name="Nature Medicine", issn="1078-8956")),
    ]
    failed = False
    for source_type, journal in checks:
        try:
            papers = source_type(config).fetch(journal, since, until)
            sample = papers[0].title if papers else "（该时间窗无记录）"
            print(f"{source_type.name}: {len(papers)} 篇；示例：{sample}")
        except Exception as error:  # noqa: BLE001 - smoke test reports every provider
            failed = True
            print(f"{source_type.name}: 失败：{error}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
