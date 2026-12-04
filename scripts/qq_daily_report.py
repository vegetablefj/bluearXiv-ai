"""Preview or send a bluearXiv edition to a QQ group."""

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from bs4 import BeautifulSoup

from scripts.generate_html import DOCS_DIR, parse_daily_report, parse_date
from scripts.qq_bot_client import QQBotError, send_group_messages


SITE_URL = "http://bluearxiv.cn"
ARXIV_PAPER_URL = "https://arxiv.org/abs/"
# Keep each paper in one message. The opening message links to the full edition.
MESSAGE_BUDGET_BYTES = 1700
QQ_ENV = ("QQ_BOT_APP_ID", "QQ_BOT_APP_SECRET", "QQ_BOT_GROUP_OPENID")
CLOSING = "终于打完了喵, 累死了喵. 祝大家科研顺利喵!"


@dataclass(frozen=True)
class FeaturedPaper:
    url: str
    title: str
    authors: str
    categories: str
    abstract: str


def read_featured_papers(content: str, featured_titles: dict) -> list[FeaturedPaper]:
    if not featured_titles:
        return []

    papers = {}
    for card in BeautifulSoup(content, "html.parser").select("#selection .paper-item"):
        link = card.select_one(f'.paper-title a[href^="{ARXIV_PAPER_URL}"]')
        if link is None:
            continue
        url = link["href"]
        paper_id = url.removeprefix(ARXIV_PAPER_URL)
        if paper_id not in featured_titles or paper_id in papers:
            continue

        title, authors = featured_titles[paper_id]
        categories = " / ".join(tag.get_text(strip=True) for tag in card.select(".paper-categories .category-tag"))
        abstract = card.select_one(".paper-comment > div")
        papers[paper_id] = FeaturedPaper(
            url,
            " ".join(title.split()),
            " ".join(authors.split()),
            categories,
            abstract.get_text("\n", strip=True) if abstract is not None else "",
        )
    if papers.keys() != featured_titles.keys():
        raise ValueError("无法从日报读取全部精选论文。")
    return list(papers.values())


def load_report(docs_dir: Path, edition_date: date) -> dict:
    next_date = edition_date + timedelta(days=1)
    filenames = {
        f"daily_{edition_date}.html": edition_date,
        f"daily_{edition_date}-backfill.html": edition_date,
        # Older permalinks may have a filename one day later than the edition.
        f"daily_{next_date}.html": next_date,
    }
    for filename, file_date in filenames.items():
        path = docs_dir / filename
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8")
        report, canonical_filename = parse_daily_report(content, path.name, file_date)
        if report["date"] != edition_date:
            continue
        if canonical_filename and canonical_filename != path.name:
            raise ValueError(f"该日期是历史别名，请使用 {canonical_filename} 对应的日报日期。")
        if not report["category_counts"] or report["total_papers"] <= 0:
            raise ValueError("日报里没有有效的论文统计。")
        report["featured_papers"] = read_featured_papers(content, report["featured_papers"])
        return report
    raise ValueError(f"没有找到 {edition_date} 的日报，已检查 daily_{edition_date}.html 和旧归档。")


def render_paper(paper: FeaturedPaper, number: int) -> str:
    header = (
        f"{paper.url}\n{number}. {paper.title or '无标题'}\n作者 {paper.authors or '未列出'}\n"
        f"分类 {paper.categories or '未列出'}\n摘要\n"
    )
    abstract = paper.abstract or "摘要暂不可用。"
    remaining = MESSAGE_BUDGET_BYTES - len(header.encode("utf-8"))
    encoded_abstract = abstract.encode("utf-8")
    if len(encoded_abstract) <= remaining:
        return header + abstract

    note = "…（完整摘要见当期日报）"
    remaining -= len(note.encode("utf-8"))
    if remaining < 4:
        raise ValueError("精选论文的基本信息过长，无法放进一条群消息。")
    excerpt = encoded_abstract[:remaining].decode("utf-8", errors="ignore").rstrip()
    return header + excerpt + note


def render_messages(greeting_date: date, report: dict | None) -> list[str]:
    greeting = f"大家好喵, 今天是{greeting_date.year}年{greeting_date.month}月{greeting_date.day}日喵!"
    if report is None:
        return [greeting + "\n今天arXiv没有新文章喵, 大家继续睡大觉喵!"]

    featured = report["featured_papers"]
    stats = ", ".join(
        f"{count}篇{'其他' if category == 'others' else category.removeprefix('math.')}"
        for category, count in report["category_counts"].items()
    )
    selection = (
        f"有{len(featured)}篇文章被精选了喵!" if featured else "其中没有精选文章, 大家继续睡大觉喵!"
    )
    opening = (
        f"{greeting}\n今天的arXiv在咱喵关心的领域, 一共有{report['total_papers']}篇新文章, "
        f"其中有{stats}, {selection}\n\n{SITE_URL}/{report['filename']}"
    )
    if featured:
        opening += "\n\n下面是精选文章的信息喵!"
    if len(opening.encode("utf-8")) > MESSAGE_BUDGET_BYTES:
        raise ValueError("日报统计超出群消息长度预算。")
    if not featured:
        return [opening]

    messages = [opening, *(render_paper(paper, number) for number, paper in enumerate(featured, start=1))]
    last_message = f"{messages[-1]}\n\n{CLOSING}"
    if len(last_message.encode("utf-8")) <= MESSAGE_BUDGET_BYTES:
        messages[-1] = last_message
    else:
        messages.append(CLOSING)
    return messages


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="预览或主动发送 bluearXiv QQ 群日报")
    parser.add_argument("--date", required=True, help="日报日期（北京时间，YYYY-MM-DD）")
    parser.add_argument("--greeting-date", help="开场使用的北京时间日期，默认使用日报日期")
    parser.add_argument("--docs-dir", type=Path, default=DOCS_DIR, help="日报 HTML 所在目录")
    parser.add_argument("--no-new-articles", action="store_true", help="已确认没有新论文时使用的文案")
    parser.add_argument("--send", action="store_true", help="向已配置的 QQ 群发送。省略时仅预览")
    args = parser.parse_args(argv)

    try:
        edition_date = date.fromisoformat(parse_date(args.date))
        greeting_date = date.fromisoformat(parse_date(args.greeting_date)) if args.greeting_date else edition_date
        report = None if args.no_new_articles else load_report(args.docs_dir, edition_date)
        messages = render_messages(greeting_date, report)
        if not args.send:
            print("\n\n────────\n\n".join(messages))
            return 0
        credentials = [os.environ.get(name, "").strip() for name in QQ_ENV]
        missing = [name for name, value in zip(QQ_ENV, credentials) if not value]
        if missing:
            raise ValueError("缺少 QQ 配置项 " + "、".join(missing))
        app_id, app_secret, group_openid = credentials
        send_group_messages(app_id, app_secret, group_openid, messages)
    except (OSError, ValueError, QQBotError) as error:
        print(f"QQ 日报处理失败：{error}", file=sys.stderr)
        return 1

    print(f"QQ 已受理 {args.date} 的 {len(messages)} 条日报消息。")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
