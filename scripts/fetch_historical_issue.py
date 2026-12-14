"""Recover an announcement still present in arXiv's recent listings."""

import re
import time
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

if __package__:
    from .fetch_paper_ids import ARXIV_BASE_URL, CATEGORIES, REQUEST_DELAY, extract_paper_info
else:
    from fetch_paper_ids import ARXIV_BASE_URL, CATEGORIES, REQUEST_DELAY, extract_paper_info


RECENT_HEADING = re.compile(r'([A-Za-z]{3}, \d{1,2} [A-Za-z]{3} \d{4}) \(showing ([\d,]+) of ([\d,]+) entr(?:y|ies)\s*\)')
RECENT_ISSUE_LIMIT = 5
IDENTIFIER = re.compile(r'(\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*/\d{7})(v[1-9]\d*)?')
CROSS_LIST = re.compile(r'\(cross-list from ([^)]+)\)')
ATOM_API = 'https://export.arxiv.org/api/query'
ATOM_NAMESPACES = {'atom': 'http://www.w3.org/2005/Atom', 'arxiv': 'http://arxiv.org/schemas/atom'}
ATOM_BATCH_SIZE = 50
ATOM_PAUSE = 3


def _recent_sections(content: bytes):
    """Index each dated heading once, retaining duplicates for validation."""
    page = BeautifulSoup(content, 'html.parser')
    sections = {}
    for heading in page.select('dl > h3'):
        match = RECENT_HEADING.fullmatch(heading.get_text(' ', strip=True))
        if match:
            day = datetime.strptime(match[1], '%a, %d %b %Y').date()
            visible, total = (int(count.replace(',', '')) for count in match.group(2, 3))
            sections.setdefault(day, []).append((heading, visible, total))
    return sections


def parse_recent_listing(content: bytes, day: date, category: str) -> dict[str, list[str]]:
    """Return paper IDs, preserving the primary-first category order from arXiv."""
    return _parse_section(_recent_sections(content), day, category)


def _parse_section(sections, day, category):
    if len(sections.get(day, [])) != 1:
        raise ValueError(f'{category}: arXiv 近期列表未提供唯一的 {day} 公告')

    heading, visible, total = sections[day][0]
    entries = []
    for sibling in heading.next_siblings:
        name = getattr(sibling, 'name', None)
        if name == 'h3':
            break
        if name == 'dt':
            entries.append(sibling)
    if visible != total or len(entries) != total:
        raise ValueError(f'{category}: arXiv 近期列表中的 {day} 公告条目不完整')

    papers = {}
    for entry in entries:
        entry_text = entry.get_text(' ', strip=True)
        if '(replaced)' in entry_text:
            continue
        paper = extract_paper_info(entry)
        if paper is None or not (identifier := IDENTIFIER.fullmatch(paper['id'])):
            raise ValueError(f'{category}: {day} 的 arXiv 论文标识符无效')
        base_id = identifier[1]
        categories = paper['categories']
        cross = CROSS_LIST.search(entry_text)
        expected_primary = cross[1] if cross else category
        if base_id in papers or not categories or categories[0] != expected_primary or category not in categories:
            raise ValueError(f'{category}: {day} 的 arXiv 论文 {base_id} 学科无效或重复')
        papers[base_id] = categories
    return papers


def parse_atom_metadata(content: bytes, identifiers: set[str]) -> dict[str, dict]:
    try:
        feed = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise ValueError('arXiv Atom 未返回有效的元数据') from error

    papers = {}
    for entry in feed.findall('atom:entry', ATOM_NAMESPACES):
        url = urlsplit(entry.findtext('atom:id', '', ATOM_NAMESPACES).strip())
        identifier = IDENTIFIER.fullmatch(url.path.removeprefix('/abs/'))
        if (url.hostname not in {'arxiv.org', 'export.arxiv.org', 'www.arxiv.org'}
                or not url.path.startswith('/abs/') or not identifier or identifier[2] != 'v1'
                or identifier[1] not in identifiers or identifier[1] in papers):
            raise ValueError('arXiv Atom 返回了未请求、重复或版本不符的论文')
        title = ' '.join(entry.findtext('atom:title', '', ATOM_NAMESPACES).split())
        abstract = entry.findtext('atom:summary', '', ATOM_NAMESPACES).strip()
        authors = [author.findtext('atom:name', '', ATOM_NAMESPACES).strip()
                   for author in entry.findall('atom:author', ATOM_NAMESPACES)]
        if not title or not abstract or not authors or not all(authors):
            raise ValueError(f'arXiv Atom 缺少 {identifier[1]} 的标题、作者或摘要')
        papers[identifier[1]] = {'title': title, 'authors': authors, 'abstract': abstract}

    if missing := identifiers.difference(papers):
        raise ValueError(f'arXiv Atom 缺少论文元数据: {", ".join(sorted(missing))}')
    return papers


def parse_abstract_metadata(content: bytes, identifier: str) -> dict:
    page = BeautifulSoup(content, 'html.parser')
    version = page.select_one('meta[property="og:url"]')
    url = urlsplit(version.get('content', '') if version else '')
    if url.hostname not in {'arxiv.org', 'www.arxiv.org'} or url.path != f'/abs/{identifier}v1':
        raise ValueError(f'arXiv 摘要页返回的论文或版本与 {identifier}v1 不符')

    title = page.select_one('meta[name="citation_title"]')
    abstract = page.select_one('meta[name="citation_abstract"]')
    title = title.get('content', '').strip() if title else ''
    abstract = abstract.get('content', '').strip() if abstract else ''
    authors = [author.get_text(' ', strip=True) for author in page.select('.authors a')]
    if not title or not abstract or not authors or not all(authors):
        raise ValueError(f'arXiv 摘要页缺少 {identifier} 的标题、作者或摘要')
    return {'title': title, 'abstract': abstract, 'authors': authors}


def fetch_original_metadata(session, identifiers):
    metadata = {}
    for offset in range(0, len(identifiers), ATOM_BATCH_SIZE):
        if offset:
            time.sleep(ATOM_PAUSE)
        batch = identifiers[offset:offset + ATOM_BATCH_SIZE]
        try:
            response = session.get(ATOM_API, params={
                'id_list': ','.join(f'{identifier}v1' for identifier in batch), 'max_results': len(batch),
            }, timeout=40)
        except (requests.Timeout, requests.ConnectionError):
            response = None
        if response is None or response.status_code in {429, 500, 502, 503, 504}:
            print('arXiv Atom 接口暂不可用，改为按间隔读取原始版本摘要页。', flush=True)
            for identifier in identifiers[offset:]:
                time.sleep(ATOM_PAUSE)
                page = session.get(f'{ARXIV_BASE_URL}/abs/{identifier}v1', timeout=30)
                page.raise_for_status()
                metadata[identifier] = parse_abstract_metadata(page.content, identifier)
            break
        response.raise_for_status()
        metadata.update(parse_atom_metadata(response.content, set(batch)))
    return metadata


def _fetch_recent_sections():
    sections = {}
    with requests.Session() as session:
        for name, category in CATEGORIES.items():
            if sections:
                time.sleep(REQUEST_DELAY)
            response = session.get(f'{ARXIV_BASE_URL}/list/{category}/recent', params={'show': 2000}, timeout=30)
            response.raise_for_status()
            sections[name] = _recent_sections(response.content)
            if not sections[name]:
                raise ValueError(f'{category}: 无法识别 arXiv 近期列表中的公告日期')
    return sections


def _listings_for_day(sections, day):
    return {name: _parse_section(sections[name], day, category) for name, category in CATEGORIES.items()}


def fetch_recent_listings() -> dict[date, dict[str, dict[str, list[str]]]]:
    """Inspect the latest five announced dates without fetching any abstracts."""
    sections = _fetch_recent_sections()
    days = {day for category_sections in sections.values() for day in category_sections}
    listings = {}
    for day in sorted(days, reverse=True)[:RECENT_ISSUE_LIMIT]:
        try:
            listings[day] = _listings_for_day(sections, day)
        except ValueError as error:
            print(f'暂缓补录 {day}，下次运行重新检查。{error}', flush=True)
    if not listings:
        raise ValueError('arXiv 近期列表中没有所有跟踪学科都完整的公告批次')
    return listings


def hydrate_issue(day: date, category_listings: dict[str, dict[str, list[str]]]) -> tuple[date, dict[str, list[dict]]]:
    """Obtain v1 metadata once per distinct paper in a verified announcement."""
    all_categories = {}
    for listing in category_listings.values():
        for identifier, subjects in listing.items():
            if all_categories.setdefault(identifier, subjects) != subjects:
                raise ValueError(f'arXiv 近期列表对 {identifier} 的学科信息不一致')
    with requests.Session() as session:
        metadata = fetch_original_metadata(session, sorted(all_categories))

    fetched_at = datetime.now(timezone.utc).isoformat()
    papers = {identifier: {'id': identifier, **metadata[identifier], 'categories': subjects, 'fetched_at': fetched_at}
              for identifier, subjects in all_categories.items()}
    return day, {name: [papers[identifier] for identifier in listing] for name, listing in category_listings.items()}


def fetch_historical_issue(day: date) -> tuple[date, dict[str, list[dict]]]:
    """Read one requested batch, including dates outside the automatic window."""
    return hydrate_issue(day, _listings_for_day(_fetch_recent_sections(), day))
