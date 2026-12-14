"""Recover missing editions from arXiv's recent announcements."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from .fetch_historical_issue import fetch_historical_issue, fetch_recent_listings, hydrate_issue
from .run_pipeline import (
    DOCS,
    PAPERS_FILE,
    STATE_FILE,
    check_output,
    deduplicate_papers,
    generate_report,
    paper_ids,
    parse_date,
    run_script,
    set_output,
    write_json,
)


class AlreadyArchived(ValueError):
    """A previously published issue, possibly under a legacy URL."""


BACKFILL_ERRORS = (OSError, ValueError, requests.RequestException, subprocess.CalledProcessError)


def latest_published_source(state_bytes):
    state = json.loads(state_bytes)
    if not isinstance(state, dict) or not isinstance(state.get("source_date"), str):
        raise ValueError("现有发布记录缺少最新的 arXiv 批次日期")
    archive_date = state.get("archive_date", state.get("report_date"))
    if not isinstance(archive_date, str):
        raise ValueError("现有发布记录缺少最新日报的归档日期")
    page = DOCS / f"daily_{parse_date(archive_date)}.html"
    if not page.is_file() or page.is_symlink():
        raise ValueError(f"现有发布记录对应的日报不存在：{page.name}")
    return parse_date(state["source_date"])


def use_backfill_path(day, expected_ids):
    regular = DOCS / f"daily_{day}.html"
    fallback = DOCS / f"daily_{day}-backfill.html"
    legacy = DOCS / f"daily_{day + timedelta(days=1)}.html"

    for page in (regular, fallback, legacy):
        if not page.is_file() or page.is_symlink():
            continue
        report = BeautifulSoup(page.read_text(encoding="utf-8"), "html.parser")
        published_date = report.select_one(".source-date time[datetime]") or report.select_one("time.edition-date[datetime]")
        if published_date and published_date["datetime"] == day.isoformat():
            raise AlreadyArchived(f"{day} 已有日报：{page.name}")
        archive_ids = set()
        for link in report.find_all("a", href=True):
            url = urlsplit(link["href"])
            if url.hostname in {"arxiv.org", "www.arxiv.org"} and url.path.startswith("/abs/"):
                archive_ids.add(url.path.removeprefix("/abs/"))
        if archive_ids == expected_ids:
            raise AlreadyArchived(f"{day} 的论文已经归档：{page.name}")

    if fallback.exists() or fallback.is_symlink():
        raise ValueError(f"补录地址已被占用：{fallback.name}")
    return fallback if regular.exists() or regular.is_symlink() else regular


def save_artifacts(artifact_dir, staged_index, staged_page, raw_dir, tex):
    artifact_docs = artifact_dir / "docs"
    live_docs = DOCS.resolve()
    if (
        artifact_dir.resolve().is_relative_to(live_docs)
        or artifact_docs.resolve().is_relative_to(live_docs)
    ):
        raise ValueError("产物路径必须位于网站发布目录之外")
    files = {
        artifact_docs / staged_index.name: staged_index,
        artifact_docs / staged_page.name: staged_page,
        artifact_dir / tex.name: tex,
        **{artifact_dir / name: raw_dir / name for name in ("all_papers_feedback.json", "categorized_papers.json")},
    }
    for target, source in files.items():
        if target.is_symlink():
            raise ValueError(f"产物路径已被符号链接占用：{target.name}")
        check_output(source)
    artifact_docs.mkdir(parents=True, exist_ok=True)
    for target, source in files.items():
        shutil.copyfile(source, target)


def publish_files(staged_page, live_page, staged_index, original_index, original_state):
    live_index = DOCS / "index.html"
    if live_index.read_bytes() != original_index or STATE_FILE.read_bytes() != original_state:
        raise ValueError("补录过程中最新日报有变化，请基于当前网站重新运行")
    # The staging directory is on the same filesystem, so a new link creates
    # the final path atomically and fails if another publisher got there first.
    os.link(staged_page, live_page)
    try:
        staged_index.replace(live_index)
    except OSError:
        live_page.unlink()
        raise


def write_edition(day, papers, live_page, original_state, artifact_dir, *, test_mode=False):
    original_index = (DOCS / "index.html").read_bytes()
    with TemporaryDirectory(prefix="bluearxiv-backfill-", dir=DOCS.parent) as temporary:
        scratch = Path(temporary)
        raw_dir = scratch / "raw"
        working_docs = scratch / "report"
        raw_dir.mkdir()
        working_docs.mkdir()
        write_json(raw_dir / PAPERS_FILE, papers)
        tex = generate_report(raw_dir, working_docs, day, day, [], test_mode)

        generated_page = working_docs / f"daily_{day}.html"
        if test_mode:
            staged_docs = working_docs
            staged_page = staged_docs / live_page.name
            if staged_page != generated_page:
                generated_page.rename(staged_page)
                run_script("generate_html.py", "--index-only", "--output-dir", staged_docs, raw_dir=raw_dir)
        else:
            staged_docs = shutil.copytree(DOCS, scratch / "archive", symlinks=True)
            staged_page = staged_docs / live_page.name
            os.link(generated_page, staged_page)
            run_script("generate_html.py", "--index-only", "--output-dir", staged_docs, raw_dir=raw_dir)

        staged_index = staged_docs / "index.html"
        save_artifacts(artifact_dir, staged_index, staged_page, raw_dir, tex)
        if not test_mode:
            publish_files(staged_page, live_page, staged_index, original_index, original_state)


def run(args):
    original_state = STATE_FILE.read_bytes()
    latest = latest_published_source(original_state)
    if args.date >= latest:
        raise ValueError(f"补录日期必须早于最新已发布批次 {latest}")

    actual_date, categories = fetch_historical_issue(args.date)
    if actual_date != args.date:
        raise ValueError(f"取得的 arXiv 批次为 {actual_date}，与请求的 {args.date} 不符")
    papers = deduplicate_papers(categories)
    if not papers:
        raise ValueError(f"{actual_date} 的 arXiv 批次没有可补录的论文")
    live_page = use_backfill_path(actual_date, paper_ids(papers))
    write_edition(actual_date, papers, live_page, original_state, args.artifact_dir, test_mode=args.test_mode)
    set_output(
        result="test" if args.test_mode else "backfilled",
        report_date=actual_date,
        source_date=actual_date,
        report_filename=live_page.name,
        paper_count=len(papers),
    )
    if args.test_mode:
        print(f"仅生成补录预览，论文数：{min(len(papers), 3)}")
    else:
        print(f"已补录 {actual_date} 的日报：{live_page.name}")


def recover_recent(artifact_dir, *, check_only=False, empty_issue_date=None):
    original_state = STATE_FILE.read_bytes()
    latest = latest_published_source(original_state)
    # A confirmed empty issue advances the scan without replacing latest.tex.
    cutoff = max(latest, empty_issue_date or latest)
    listings = fetch_recent_listings()
    recovered, failed = [], []
    print("核对近期公告批次：", ", ".join(map(str, sorted(listings))), flush=True)
    # Recover the oldest first, before it drops out of the rolling /recent list.
    for day, categories in sorted(listings.items()):
        if day == latest or day >= cutoff or not any(categories.values()):
            continue
        expected_ids = {identifier for listing in categories.values() for identifier in listing}
        try:
            live_page = use_backfill_path(day, expected_ids)
            print(f"发现缺失日报 {day}，共 {len(expected_ids)} 篇。", flush=True)
            if check_only:
                continue
            actual_date, hydrated = hydrate_issue(day, categories)
            papers = deduplicate_papers(hydrated)
            if actual_date != day or paper_ids(papers) != expected_ids:
                raise ValueError(f"{day} 的原始论文与近期公告不符")
            write_edition(day, papers, live_page, original_state, artifact_dir / str(day))
            recovered.append(live_page.name)
            print(f"已补录 {day} 的日报：{live_page.name}", flush=True)
        except AlreadyArchived:
            continue
        except BACKFILL_ERRORS as error:
            failed.append(str(day))
            print(f"补录 {day} 失败，下次运行重新检查。{error}", file=sys.stderr)
    set_output(
        checked_dates=" ".join(map(str, sorted(listings))),
        recovered_files=" ".join(recovered),
        failed_dates=" ".join(failed),
    )
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="补录缺失的历史 arXiv 日报")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--date", type=parse_date, help="待补录的 arXiv 批次日期 (YYYY-MM-DD)")
    target.add_argument("--recent", action="store_true", help="核对最近五个公告批次并补齐历史缺刊")
    parser.add_argument("--empty-issue-date", type=parse_date, help="日更已核实的零篇公告日期，供 --recent 查漏")
    parser.add_argument("--artifact-dir", type=Path, required=True, help="保存本次补录的 HTML、TeX 和论文数据")
    parser.add_argument("--test-mode", action="store_true", help="单期生成预览，近期批次仅查漏")
    args = parser.parse_args(argv)
    if args.empty_issue_date and not args.recent:
        parser.error("--empty-issue-date 仅适用于 --recent")
    try:
        if args.recent:
            return recover_recent(args.artifact_dir, check_only=args.test_mode, empty_issue_date=args.empty_issue_date)
        run(args)
    except BACKFILL_ERRORS as error:
        print(f"补录日报失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
