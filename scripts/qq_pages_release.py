"""Wait until the exact published edition is available at its public URL."""

import argparse
import re
import sys
from pathlib import Path
from time import monotonic, sleep

import requests

from scripts.generate_html import DOCS_DIR, parse_date
from scripts.qq_daily_report import SITE_URL


WAIT_SECONDS = 8 * 60
POLL_INTERVAL = 10
REQUEST_TIMEOUT = 5


def _matches_edition(response: requests.Response, expected: bytes, deadline: float) -> bool:
    if response.status_code != 200:
        return False

    offset = 0
    for chunk in response.iter_content(chunk_size=8192):
        end = offset + len(chunk)
        if monotonic() >= deadline or chunk != expected[offset:end]:
            return False
        offset = end
    return offset == len(expected) and monotonic() < deadline


def wait_for_published_edition(edition: str, commit: str, docs_dir: Path = DOCS_DIR) -> bool:
    edition = parse_date(edition)
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise ValueError("需要完整的 40 位发布提交 SHA。")

    filename = f"daily_{edition}.html"
    try:
        expected = (docs_dir / filename).read_bytes()
    except OSError as error:
        raise ValueError(f"无法读取本地日报 {filename}。") from error
    if not expected:
        raise ValueError(f"本地日报 {filename} 为空。")

    deadline = monotonic() + WAIT_SECONDS
    attempt = 0
    with requests.Session() as session:
        session.trust_env = False
        while (remaining := deadline - monotonic()) > 0:
            attempt += 1
            timeout = min(REQUEST_TIMEOUT, remaining / 2)
            try:
                with session.get(
                    f"{SITE_URL}/{filename}",
                    params={"release": commit.lower(), "check": attempt},
                    headers={"Cache-Control": "no-cache"},
                    allow_redirects=False,
                    stream=True,
                    timeout=(timeout, timeout),
                ) as response:
                    if _matches_edition(response, expected, deadline):
                        return True
            except requests.RequestException:
                # A transient DNS, HTTP, or read failure is retried until the same deadline.
                pass

            delay = min(POLL_INTERVAL, deadline - monotonic())
            if delay > 0:
                sleep(delay)
    return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="等待官网上线本轮发布的日报")
    parser.add_argument("--date", required=True, help="日报日期（YYYY-MM-DD）")
    parser.add_argument("--commit", required=True, help="发布提交的完整 SHA")
    parser.add_argument("--docs-dir", type=Path, default=DOCS_DIR, help="本地日报目录")
    args = parser.parse_args(argv)

    try:
        ready = wait_for_published_edition(args.date, args.commit, args.docs_dir)
    except ValueError as error:
        print(f"无法确认日报上线。{error}", file=sys.stderr)
        return 1
    if not ready:
        print(f"等待 {args.date} 日报上线超时。官网页面尚未与本轮发布内容一致。", file=sys.stderr)
        return 1
    print(f"{args.date} 日报已在官网上线。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
