from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from .config import EmailConfig
from .models import ScoredPaper
from .utils import clip_text

LOGGER = logging.getLogger("zotero_radar.email")


@dataclass(slots=True)
class RenderedEmail:
    subject: str
    html: str
    text: str


def _environment() -> Environment:
    environment = Environment(
        loader=PackageLoader("zotero_radar", "templates"),
        autoescape=select_autoescape(["html", "xml"]),
    )
    environment.filters["clip"] = clip_text
    return environment


def render_digest(
    email_config: EmailConfig,
    selected: list[ScoredPaper],
    candidates: list[ScoredPaper],
    profile_summary: dict[str, Any],
    ai_provider: str,
    ai_model: str,
    run_at: datetime,
) -> RenderedEmail:
    subject = f"{email_config.subject_prefix} · {run_at:%Y-%m-%d} · {len(selected)} 篇"
    context = {
        "selected": selected,
        "candidate_count": len(candidates),
        "profile": profile_summary,
        "profile_full": profile_summary.get("summary", ""),
        "profile_recent": (profile_summary.get("ai_profile") or {}).get(
            "recent_summary", ""
        ),
        "ai_provider": ai_provider,
        "ai_model": ai_model,
        "run_at": run_at,
    }
    html = _environment().get_template("email.html.j2").render(**context)
    lines = [subject, "", "长期兴趣画像：", context["profile_full"]]
    if context["profile_recent"]:
        lines.extend(["", "近期关注：", context["profile_recent"]])
    lines.append("")
    for index, item in enumerate(selected, 1):
        authors = ", ".join(item.paper.authors[:8])
        if len(item.paper.authors) > 8:
            authors += " 等"
        lines.extend(
            [
                f"{index}. {item.paper.title}",
                f"综合相关度：{item.final_score:.1f} / 100",
                f"期刊：{item.paper.journal or item.paper.source or '未提供'}",
                f"作者：{authors or '未提供'}",
                f"发表日期：{item.paper.published_at or '未提供'}",
                f"总结：{item.summary}",
                f"理由：{item.reason}",
                f"链接：{item.paper.best_url}",
                "",
            ]
        )
    lines.append(f"AI：{ai_provider} / {ai_model}")
    return RenderedEmail(subject=subject, html=html, text="\n".join(lines))


def render_review(
    selected: list[ScoredPaper],
    candidates: list[ScoredPaper],
    profile_summary: dict[str, Any],
    run_at: datetime,
    source_errors: list[str],
    ai_errors: list[str],
) -> str:
    return _environment().get_template("review.html.j2").render(
        selected=selected,
        candidates=candidates,
        profile=profile_summary,
        run_at=run_at,
        source_errors=source_errors,
        ai_errors=ai_errors,
    )


def send_digest(config: EmailConfig, rendered: RenderedEmail) -> None:
    message = EmailMessage()
    message["Subject"] = rendered.subject
    message["From"] = formataddr((config.sender_name, config.sender))
    message["To"] = ", ".join(config.recipients)
    message.set_content(rendered.text)
    message.add_alternative(rendered.html, subtype="html")

    context = ssl.create_default_context()
    if config.security == "ssl":
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=45, context=context) as smtp:
            smtp.login(config.sender, config.password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=45) as smtp:
            smtp.ehlo()
            if config.security == "starttls":
                smtp.starttls(context=context)
                smtp.ehlo()
            smtp.login(config.sender, config.password)
            smtp.send_message(message)
    LOGGER.info("邮件已发送至 %s", ", ".join(config.recipients))
