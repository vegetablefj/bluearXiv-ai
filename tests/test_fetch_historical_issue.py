import unittest
from datetime import date
from unittest.mock import Mock, patch

from scripts import fetch_historical_issue as historical


DAY = date(2026, 12, 2)
PRIMARY_ID = '2612.02420'
CROSS_ID = '2612.02315'


def listing_entry(identifier, subjects, marker=''):
    displayed = '; '.join(f'Subject ({subject})' for subject in subjects)
    return (
        f'<dt><a name="item1">[1]</a> <a href="/abs/{identifier}">arXiv:{identifier}</a> {marker}</dt>'
        f'<dd><div class="list-subjects">Subjects: {displayed}</div></dd>'
    )


def dated_section(entries, visible, total, date_text='Wed, 2 Dec 2026'):
    return (f'<dl id="articles"><h3>{date_text} (showing {visible} of {total} entries )</h3>'
            f'{entries}</dl>')


def atom_entry(identifier, *, version='v1', summary='An authentic abstract with $x &lt; y$.'):
    return (f'<entry><id>https://arxiv.org/abs/{identifier}{version}</id><title>A paper</title>'
            f'<summary>{summary}</summary><author><name>A. Author</name></author></entry>')


def atom_feed(*entries):
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{"".join(entries)}</feed>'.encode()


def response(content):
    return Mock(content=content)


class HistoricalListingTests(unittest.TestCase):
    def test_selects_the_requested_dated_section_and_preserves_primary_category(self):
        primary = listing_entry(PRIMARY_ID, ('math.AG', 'math.RT'))
        cross = listing_entry(CROSS_ID, ('math.RT', 'math.AG'), '(cross-list from math.RT)')
        replacement = listing_entry('2612.12345', ('math.AG',), '(replaced)')
        other_day = dated_section(primary, 1, 1, date_text='Thu, 3 Dec 2026')
        content = (other_day + dated_section(primary + cross + replacement, 3, 3)).encode()

        self.assertEqual(historical.parse_recent_listing(content, DAY, 'math.AG'), {
            PRIMARY_ID: ['math.AG', 'math.RT'], CROSS_ID: ['math.RT', 'math.AG'],
        })

    def test_missing_partial_or_duplicate_sections_fail(self):
        entry = listing_entry(PRIMARY_ID, ('math.AG',))
        for invalid in (
            dated_section(entry, 1, 1, date_text='Thu, 3 Dec 2026'),
            dated_section(entry, 1, 2),
            dated_section(entry, 2, 2),
            dated_section(entry + entry, 2, 2),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                historical.parse_recent_listing(invalid.encode(), DAY, 'math.AG')


class RecentAnnouncementsTests(unittest.TestCase):
    def fetch(self, ag, rt):
        with (
            patch.object(historical, 'CATEGORIES', {'AG': 'math.AG', 'RT': 'math.RT'}),
            patch.object(historical.requests, 'Session') as session,
            patch.object(historical.time, 'sleep'),
            patch.object(historical, 'fetch_original_metadata') as metadata,
        ):
            get = session.return_value.__enter__.return_value.get
            get.side_effect = [response(ag.encode()), response(rt.encode())]
            listings = historical.fetch_recent_listings()
            self.assertEqual([call.args[0] for call in get.call_args_list], [
                f'{historical.ARXIV_BASE_URL}/list/math.AG/recent',
                f'{historical.ARXIV_BASE_URL}/list/math.RT/recent',
            ])
            metadata.assert_not_called()
            return listings

    def test_uses_five_actual_announcements_across_the_weekend_and_preserves_empty_sections(self):
        dates = ['Tue, 1 Dec 2026', 'Wed, 2 Dec 2026', 'Thu, 3 Dec 2026',
                 'Fri, 4 Dec 2026', 'Mon, 7 Dec 2026', 'Tue, 8 Dec 2026']
        ag = ''.join(dated_section(listing_entry(f'2612.{10000 + n}', ['math.AG']), 1, 1, day)
                     for n, day in enumerate(dates))
        rt = ''.join(dated_section('', 0, 0, day) for day in reversed(dates))
        listings = self.fetch(ag, rt)
        self.assertEqual(list(listings), [date(2026, 12, day) for day in (8, 7, 4, 3, 2)])
        self.assertEqual(listings[DAY], {'AG': {'2612.10001': ['math.AG']}, 'RT': {}})

    def test_incomplete_missing_and_duplicate_days_are_deferred_individually(self):
        good = dated_section('', 0, 0)
        missing = dated_section('', 0, 0, 'Thu, 3 Dec 2026')
        partial = dated_section('', 0, 1, 'Fri, 4 Dec 2026')
        duplicate = dated_section('', 0, 0, 'Mon, 7 Dec 2026')
        ag = good + missing + partial + duplicate + duplicate
        rt = good + dated_section('', 0, 0, 'Fri, 4 Dec 2026') + duplicate
        self.assertEqual(self.fetch(ag, rt), {DAY: {'AG': {}, 'RT': {}}})

    def test_no_shared_announcement_is_an_error(self):
        with self.assertRaisesRegex(ValueError, '没有所有跟踪学科'):
            self.fetch(dated_section('', 0, 0), dated_section('', 0, 0, 'Thu, 3 Dec 2026'))


class HistoricalMetadataTests(unittest.TestCase):
    def test_validates_versions_and_requires_complete_metadata(self):
        valid = atom_entry(PRIMARY_ID)
        self.assertEqual(historical.parse_atom_metadata(atom_feed(valid), {PRIMARY_ID}), {
            PRIMARY_ID: {'title': 'A paper', 'authors': ['A. Author'], 'abstract': 'An authentic abstract with $x < y$.'},
        })
        for invalid in (
            atom_feed(), atom_feed(valid, valid), atom_feed(atom_entry(CROSS_ID)),
            atom_feed(atom_entry(PRIMARY_ID, version='v2')), atom_feed(atom_entry(PRIMARY_ID, summary='')),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                historical.parse_atom_metadata(invalid, {PRIMARY_ID})

    def test_fetch_deduplicates_cross_lists_before_requesting_original_metadata(self):
        ag = listing_entry(PRIMARY_ID, ('math.AG', 'math.RT'))
        cross = listing_entry(PRIMARY_ID, ('math.AG', 'math.RT'), '(cross-list from math.AG)')
        rt = listing_entry(CROSS_ID, ('math.RT',))
        with (
            patch.object(historical, 'CATEGORIES', {'AG': 'math.AG', 'RT': 'math.RT'}),
            patch.object(historical.requests, 'Session') as session,
            patch.object(historical.time, 'sleep'),
        ):
            get = session.return_value.__enter__.return_value.get
            get.side_effect = [
                response(dated_section(ag, 1, 1).encode()),
                response(dated_section(rt + cross, 2, 2).encode()),
                response(atom_feed(atom_entry(CROSS_ID), atom_entry(PRIMARY_ID))),
            ]

            source_date, category_papers = historical.fetch_historical_issue(DAY)

        self.assertEqual(source_date, DAY)
        self.assertEqual([paper['id'] for paper in category_papers['RT']], [CROSS_ID, PRIMARY_ID])
        self.assertEqual(category_papers['AG'][0], category_papers['RT'][1])
        self.assertEqual(category_papers['AG'][0]['categories'], ['math.AG', 'math.RT'])
        get.assert_called_with(historical.ATOM_API, params={
            'id_list': f'{CROSS_ID}v1,{PRIMARY_ID}v1', 'max_results': 2,
        }, timeout=40)

    def test_atom_unavailable_falls_back_to_validated_original_abstract_page(self):
        html = (
            f'<meta property="og:url" content="https://arxiv.org/abs/{PRIMARY_ID}v1">'
            '<meta name="citation_title" content="A paper">'
            '<meta name="citation_abstract" content="The authentic abstract.">'
            '<div class="authors"><a>A. Author</a></div>'
        ).encode()
        expected = {PRIMARY_ID: {
            'title': 'A paper', 'abstract': 'The authentic abstract.', 'authors': ['A. Author'],
        }}
        for failure in (Mock(status_code=429), historical.requests.ReadTimeout()):
            with self.subTest(failure=failure), patch.object(historical.time, 'sleep') as sleep:
                session = Mock()
                session.get.side_effect = [failure, response(html)]
                self.assertEqual(historical.fetch_original_metadata(session, [PRIMARY_ID]), expected)
                sleep.assert_called_once_with(historical.ATOM_PAUSE)
                session.get.assert_called_with(f'{historical.ARXIV_BASE_URL}/abs/{PRIMARY_ID}v1', timeout=30)
        with self.assertRaisesRegex(ValueError, '版本'):
            historical.parse_abstract_metadata(html.replace(b'v1', b'v2'), PRIMARY_ID)


if __name__ == '__main__':
    unittest.main()
