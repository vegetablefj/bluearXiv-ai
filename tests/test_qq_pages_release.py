import io
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from scripts import qq_pages_release


class QQPagesReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.docs = Path(temporary.name)
        self.edition = "2026-12-01"
        self.commit = "b" * 40
        self.html = b"<!doctype html>\n<p>The current edition</p>\n"
        self.report = self.docs / f"daily_{self.edition}.html"
        self.report.write_bytes(self.html)

        self.elapsed = 0
        clock = patch.object(qq_pages_release, "monotonic", side_effect=lambda: self.elapsed)
        sleep = patch.object(qq_pages_release, "sleep", side_effect=self.advance)
        session = patch.object(qq_pages_release.requests, "Session")
        for patcher in (clock, sleep, session):
            self.addCleanup(patcher.stop)
        clock.start()
        self.sleep = sleep.start()
        self.session_factory = session.start()
        self.session = self.session_factory.return_value.__enter__.return_value

    def advance(self, seconds):
        self.elapsed += seconds

    def response(self, status, *chunks):
        return nullcontext(Mock(status_code=status, iter_content=Mock(return_value=iter(chunks))))

    def test_waits_for_exact_direct_200_then_reports_ready(self):
        self.session.get.side_effect = [
            self.response(404, self.html),
            self.response(302, self.html),
            self.response(200, b"<p>Old edition</p>"),
            self.response(200, self.html[:-1]),
            self.response(200, self.html, b" "),
            self.response(200, self.html[:7], self.html[7:]),
        ]

        self.assertTrue(qq_pages_release.wait_for_published_edition(self.edition, self.commit, self.docs))
        self.assertEqual(self.sleep.call_count, 5)
        self.assertFalse(self.session.trust_env)
        for attempt, call in enumerate(self.session.get.call_args_list, start=1):
            self.assertEqual(call.args, (f"{qq_pages_release.SITE_URL}/{self.report.name}",))
            self.assertEqual(call.kwargs["params"], {"release": self.commit, "check": attempt})
            self.assertEqual(call.kwargs["headers"], {"Cache-Control": "no-cache"})
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_recovers_from_temporary_failure(self):
        self.session.get.side_effect = [requests.Timeout(), self.response(200, self.html)]

        self.assertTrue(qq_pages_release.wait_for_published_edition(self.edition, self.commit, self.docs))
        self.sleep.assert_called_once_with(qq_pages_release.POLL_INTERVAL)

    def test_deadline_caps_poll_and_reports_failure_without_exposing_response(self):
        self.session.get.side_effect = requests.ConnectionError("untrusted diagnostic")

        with patch.object(qq_pages_release, "WAIT_SECONDS", 13), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            result = qq_pages_release.main(["--date", self.edition, "--commit", self.commit, "--docs-dir", str(self.docs)])

        self.assertEqual(result, 1)
        self.assertIn("超时", errors.getvalue())
        self.assertNotIn("untrusted diagnostic", errors.getvalue())
        self.assertEqual(self.session.get.call_count, 2)
        self.assertEqual(self.elapsed, 13)
        self.assertEqual(self.session.get.call_args.kwargs["timeout"], (1.5, 1.5))

    def test_invalid_or_missing_edition_stops_before_network(self):
        for edition, commit in (("2026-02-30", self.commit), (self.edition, "abc"), ("2026-12-02", self.commit)):
            with self.subTest(edition=edition, commit=commit), self.assertRaises(ValueError):
                qq_pages_release.wait_for_published_edition(edition, commit, self.docs)
        self.session_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
