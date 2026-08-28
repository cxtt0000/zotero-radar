from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import yaml

from .config import ConfigError, load_config
from .emailer import render_digest, send_digest
from .enrichment import enrich_missing_abstracts
from .fetcher import attach_journal_quality, fetch_all
from .llm import judge_candidates, make_client
from .models import Paper, ScoredPaper
from .pipeline import refresh_profile, run_pipeline
from .profile import ProfileStore, recommend_journals
from .ranking import finalize_ranked, machine_rank
from .storage import StateStore
from .utils import atomic_write_json, configure_logging, read_json, utc_now


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="zotero-radar", description="Zotero 智能文献雷达")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--verbose", action="store_true", help="显示详细日志")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="生成一份可编辑的配置文件")
    init.add_argument("--force", action="store_true", help="覆盖已有配置")

    run = commands.add_parser("run", help="执行完整日报流程")
    run.add_argument("--dry-run", action="store_true", help="完整运行但不发邮件、不写发送状态")
    run.add_argument("--no-send", action="store_true", help="生成邮件和审核页，但不发送")
    run.add_argument("--no-ai", action="store_true", help="仅使用本地机器评分")
    run.add_argument("--force-profile", action="store_true", help="忽略 14 天周期，强制重建画像")

    profile = commands.add_parser("profile", help="生成或查看画像")
    profile.add_argument("--force", action="store_true", help="强制重建画像")
    profile.add_argument("--no-ai", action="store_true", help="不使用 AI 润色画像摘要")
    profile.add_argument("--json", action="store_true", help="在终端输出完整画像 JSON")

    journals = commands.add_parser("journals", help="输出待人工审核的期刊建议")
    journals.add_argument("--limit", type=int, default=15)

    fetch = commands.add_parser("fetch", help="单独抓取期刊文章并保存 JSON")
    fetch.add_argument("--since", required=True, help="起始日期，例如 2026-08-20")
    fetch.add_argument("--until", help="结束日期，默认今天")
    fetch.add_argument("--output", default="fetched.json")

    enrich = commands.add_parser("enrich", help="为已抓取的 JSON 补全摘要并使用本地缓存")
    enrich.add_argument("--input", required=True)
    enrich.add_argument("--output", default="enriched.json")

    screen = commands.add_parser("screen", help="单独筛选一份已抓取的 JSON")
    screen.add_argument("--input", required=True)
    screen.add_argument("--output", default="screened.json")
    screen.add_argument("--no-ai", action="store_true")
    screen.add_argument(
        "--reuse-ai", action="store_true", help="输入为已完成 AI 复评的候选，仅重新合成分数"
    )
    screen.add_argument("--selected-output", help="同时保存达到推送条件的最终文献")

    send = commands.add_parser("send", help="重新发送某次运行目录中的结果")
    send.add_argument("--run-dir", required=True)
    send.add_argument("--preview-only", action="store_true", help="重新渲染邮件但不发送")

    doctor = commands.add_parser("doctor", help="检查配置与本地画像状态")
    doctor.add_argument("--no-ai", action="store_true", help="不要求 AI 配置")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    try:
        if args.command == "init":
            _init_config(Path(args.config), args.force)
            return

        config = load_config(args.config)
        if getattr(args, "no_ai", False):
            config.ai.enabled = False
        if args.command == "run" and (args.dry_run or args.no_send):
            config.email.enabled = False

        if args.command == "run":
            config.validate("run")
            result = run_pipeline(
                config,
                force_profile=args.force_profile,
                dry_run=args.dry_run,
                allow_ai=not args.no_ai,
                allow_send=not args.no_send,
            )
            print(
                f"状态：{result.status}\n抓取：{result.fetched_count} 篇\n"
                f"候选：{result.candidate_count} 篇\n推荐：{result.selected_count} 篇\n"
                f"邮件：{'已发送' if result.email_sent else '未发送'}\n运行目录：{result.run_dir}"
            )
            if result.message:
                print(result.message)
        elif args.command == "profile":
            config.validate("profile")
            _, summary, refreshed, errors = refresh_profile(
                config, force=args.force, allow_ai=not args.no_ai
            )
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                _print_profile_summary(summary, config.storage.root, refreshed)
            if errors:
                print("\n".join(errors), file=sys.stderr)
        elif args.command == "journals":
            store = ProfileStore(config.storage.root)
            if not store.exists():
                raise RuntimeError("尚未生成画像；请先运行 zotero-radar profile")
            suggestions = recommend_journals(store.summary(), args.limit)
            path = config.storage.root / "journal_suggestions.json"
            atomic_write_json(path, suggestions)
            print(yaml.safe_dump({"journals": suggestions}, allow_unicode=True, sort_keys=False))
            print(f"完整建议已保存：{path}")
        elif args.command == "fetch":
            since = _date(args.since)
            until = _date(args.until) if args.until else utc_now()
            papers, errors = fetch_all(config.sources, since, until)
            atomic_write_json(Path(args.output).resolve(), [paper.to_dict() for paper in papers])
            print(f"已保存 {len(papers)} 篇：{Path(args.output).resolve()}")
            if errors:
                print("部分来源失败：\n- " + "\n- ".join(errors), file=sys.stderr)
        elif args.command == "enrich":
            papers = [Paper.from_dict(item) for item in read_json(Path(args.input).resolve(), [])]
            stats = enrich_missing_abstracts(papers, config.sources, config.storage.root)
            output_path = Path(args.output).resolve()
            atomic_write_json(output_path, [paper.to_dict() for paper in papers])
            print(
                f"已保存 {len(papers)} 篇：{output_path}\n"
                f"摘要缺失：{stats.initially_missing} -> {stats.remaining_missing}\n"
                f"缓存：{stats.cache_hits}；Semantic Scholar：{stats.semantic_scholar}；"
                f"出版社页面：{stats.publisher}"
            )
            if stats.errors:
                print("部分摘要来源失败：\n- " + "\n- ".join(stats.errors), file=sys.stderr)
        elif args.command == "screen":
            config.validate("screen")
            raw = read_json(Path(args.input).resolve(), [])
            if args.reuse_ai:
                candidates = [ScoredPaper.from_dict(item) for item in raw]
                for item in candidates:
                    item.selected = False
                ai_used = any(item.ai_score is not None for item in candidates)
            else:
                papers = [Paper.from_dict(item) for item in raw]
                enrich_missing_abstracts(papers, config.sources, config.storage.root)
                attach_journal_quality(papers, config.sources.journals)
                profile = ProfileStore(config.storage.root).load()
                candidates = machine_rank(papers, profile, config.screening)
                ai_used = False
                if not args.no_ai and config.ai.enabled and candidates:
                    client = make_client(config.ai)
                    if client:
                        summary = ProfileStore(config.storage.root).summary()
                        judge_candidates(
                            client,
                            candidates,
                            summary,
                            config.ai.language,
                            config.ai.batch_size,
                            config.screening.daily_limit,
                        )
                        ai_used = any(item.ai_score is not None for item in candidates)
            selected = finalize_ranked(candidates, config.screening, ai_used)
            atomic_write_json(Path(args.output).resolve(), [item.to_dict() for item in candidates])
            print(f"已保存 {len(candidates)} 篇候选：{Path(args.output).resolve()}")
            if args.selected_output:
                selected_path = Path(args.selected_output).resolve()
                atomic_write_json(selected_path, [item.to_dict() for item in selected])
                print(f"已保存 {len(selected)} 篇最终文献：{selected_path}")
        elif args.command == "send":
            config.validate("send")
            run_dir = Path(args.run_dir).resolve()
            selected = [ScoredPaper.from_dict(item) for item in read_json(run_dir / "selected.json", [])]
            candidates = [
                ScoredPaper.from_dict(item) for item in read_json(run_dir / "ai_candidates.json", [])
            ]
            profile_summary = read_json(run_dir / "profile_used.json", {})
            manifest = read_json(run_dir / "manifest.json", {})
            ai = manifest.get("ai", {})
            rendered = render_digest(
                config.email,
                selected,
                candidates,
                profile_summary,
                ai.get("provider", "未知"),
                ai.get("model", "未知"),
                utc_now(),
            )
            (run_dir / "email.html").write_text(rendered.html, encoding="utf-8")
            (run_dir / "email.txt").write_text(rendered.text, encoding="utf-8")
            if args.preview_only:
                print(f"邮件预览已更新：{run_dir / 'email.html'}")
                return
            send_digest(config.email, rendered)
            StateStore(config.storage.root, config.storage.sent_history_days).mark_success(
                selected, advance_cursor=False
            )
            print(f"已重新发送：{len(selected)} 篇")
        elif args.command == "doctor":
            config.validate("doctor")
            store = ProfileStore(config.storage.root)
            enabled = sum(journal.enabled for journal in config.sources.journals)
            print("配置格式：正常")
            print(f"画像：{'存在' if store.exists() else '尚未生成'}")
            if store.exists():
                summary = store.summary()
                print(
                    f"画像样本：{summary.get('item_count', 0)} 篇；"
                    f"摘要：{summary.get('abstract_count', 0)} 篇；"
                    f"离群降权：{summary.get('downweighted_outliers', 0)} 篇"
                )
                print(f"画像文字来源：{summary.get('summary_source', '未知')}")
            print(f"已启用期刊：{enabled}")
            print(f"数据目录：{config.storage.root}")
    except (ConfigError, ValueError, RuntimeError) as error:
        print(f"错误：{error}", file=sys.stderr)
        raise SystemExit(2) from error


def _init_config(destination: Path, force: bool) -> None:
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not force:
        print(f"配置已存在，未覆盖：{destination}")
    else:
        destination.write_text(_template_content("config.example.yaml"), encoding="utf-8")
        print(f"已生成配置：{destination}")

    secrets_destination = destination.parent / "secrets.env"
    if secrets_destination.exists():
        print(f"密钥文件已存在，未覆盖：{secrets_destination}")
    else:
        secrets_destination.write_text(
            _template_content("secrets.env.example"), encoding="utf-8"
        )
        print(f"已生成密钥文件：{secrets_destination}")


def _template_content(name: str) -> str:
    packaged = files("zotero_radar").joinpath(name)
    source = Path(__file__).resolve().parents[2] / name
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    if source.exists():
        return source.read_text(encoding="utf-8")
    raise ConfigError(f"安装包中找不到模板：{name}")


def _date(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _print_profile_summary(summary: dict[str, object], root: Path, refreshed: bool) -> None:
    item_count = int(summary.get("item_count", 0) or 0)
    abstract_count = int(summary.get("abstract_count", 0) or 0)
    coverage = (abstract_count / item_count * 100) if item_count else 0
    scan = summary.get("zotero_scan", {})
    scan = scan if isinstance(scan, dict) else {}
    print("\n画像生成结果")
    print(f"- 状态：{'已重新计算' if refreshed else '复用数值缓存'}")
    if scan:
        print(f"- Zotero 顶层记录：{scan.get('top_level_items', item_count)} 条")
        print(
            f"- 配置筛除：类型 {scan.get('excluded_by_type', 0)} 条，"
            f"收藏夹 {scan.get('excluded_by_collection', 0)} 条，"
            f"缺标题 {scan.get('excluded_missing_title', 0)} 条"
        )
    print(f"- 实际用于画像：{item_count} 篇")
    print(f"- 含摘要：{abstract_count} 篇（{coverage:.1f}%）")
    print(f"- 近期样本：{summary.get('recent_item_count', 0)} 篇")
    print(f"- 离群降权：{summary.get('downweighted_outliers', 0)} 篇")
    print(f"- 文字画像来源：{summary.get('summary_source', '未知')}")
    print(f"- 摘要：{summary.get('summary', '')}")
    print(f"- 完整 JSON：{root / 'profile' / 'current.json'}")
    print(f"- 可读文本：{root / 'profile' / 'current.txt'}")
