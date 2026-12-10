import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from unittest.mock import call, patch

from scripts import run_pipeline as pipeline
from scripts.fetch_paper_ids import parse_listing


PAPER = {
    "id": "2611.12345",
    "title": "A sample paper",
    "abstract": "An abstract.",
    "authors": ["A. Author"],
    "categories": ["math.AG"],
}
SOURCE_DATE = date(2026, 11, 26)
LEGACY_ARCHIVE_DATE = date(2026, 11, 27)


def listing_section(name, identifier, showing=1, total=1):
    return (
        f'<h3>{name} (showing {showing} of {total} entries)</h3>'
        f'<dl><dt><a href="/abs/{identifier}">paper</a></dt>'
        '<dd><div class="list-title">Title: A paper</div></dd></dl>'
    )


class ListingTests(unittest.TestCase):
    def test_extracts_date_new_and_cross_listed_papers(self):
        html = '<h3>Showing new listings for Thursday, 26 November 2026</h3>'
        html += listing_section("New submissions", "2611.12345")
        html += listing_section("Cross submissions", "2611.12346")
        html += listing_section("Replacement submissions", "2611.00001")

        announced, papers = parse_listing(html, "math.AG")

        self.assertEqual(announced, SOURCE_DATE)
        self.assertEqual([paper["id"] for paper in papers], ["2611.12345", "2611.12346"])

    def test_rejects_incomplete_listing(self):
        html = '<h3>Showing new listings for Thursday, 26 November 2026</h3>'
        html += listing_section("New submissions", "2611.12345", total=2)
        with self.assertRaisesRegex(ValueError, "未显示完整列表"):
            parse_listing(html, "math.AG")


class PublicationTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = Path(contexts.enter_context(tempfile.TemporaryDirectory()))
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.index = self.docs / "index.html"
        self.index.write_text("previous index", encoding="utf-8")
        self.tex = self.root / "latest.tex"
        self.tex.write_text("previous TeX", encoding="utf-8")
        self.state = self.root / "data" / "pipeline_state.json"
        contexts.enter_context(patch.multiple(pipeline, ROOT=self.root, DOCS=self.docs, STATE_FILE=self.state))
        contexts.enter_context(patch.object(pipeline, "set_output"))
        self.fetch = contexts.enter_context(
            patch.object(pipeline, "fetch_latest_issue", return_value=(SOURCE_DATE, {"math.AG": [PAPER]}))
        )
        self.args = Namespace(
            date=None, scheduled_date=None, cache_dir=None, cache_output_dir=None, artifact_dir=None, test_mode=False
        )

    def assert_publication_output(self, source_date, archive_date, *, already_published=False):
        pipeline.set_output.assert_any_call(
            report_date=source_date, archive_date=archive_date, source_date=source_date,
            paper_count=1, already_published=str(already_published).lower(),
        )

    def use_cache(self):
        self.args.cache_dir = self.root / "cache"
        pipeline.write_json(self.args.cache_dir / pipeline.ISSUE_FILE, pipeline.issue_metadata(SOURCE_DATE, [PAPER]))
        pipeline.write_json(self.args.cache_dir / pipeline.PAPERS_FILE, [PAPER])

    def generate(self, raw_dir, docs, archive_date, source_date, checked_at_args, test_mode):
        (docs / f"daily_{archive_date}.html").write_text("new edition", encoding="utf-8")
        tex = raw_dir / f"daily_feedback_{source_date}.tex"
        tex.write_text("new TeX", encoding="utf-8")
        return tex

    def test_delayed_schedule_publishes_yesterdays_unpublished_announcement(self):
        self.args.scheduled_date = date(2026, 11, 27)
        with patch.object(pipeline, "generate_report", side_effect=self.generate) as generate_report:
            pipeline.run(self.args)
        self.assertEqual(generate_report.call_args.args[2:4], (SOURCE_DATE, SOURCE_DATE))
        self.assert_publication_output(SOURCE_DATE, SOURCE_DATE)
        pipeline.set_output.assert_called_with(result="generated")
        self.assertEqual(pipeline.read_json(self.state)["source_date"], str(SOURCE_DATE))

    def test_scheduled_check_waits_when_source_is_from_a_future_date(self):
        self.args.scheduled_date = date(2026, 11, 25)
        with patch.object(pipeline, "run_script") as run_script:
            pipeline.run(self.args)
        run_script.assert_not_called()
        pipeline.set_output.assert_called_once_with(source_date=SOURCE_DATE, result="waiting")
        self.assertEqual(self.index.read_text(encoding="utf-8"), "previous index")
        self.assertFalse(self.state.exists())

    def test_scheduled_check_leaves_newer_publication_intact(self):
        self.args.scheduled_date = LEGACY_ARCHIVE_DATE
        newer = {**pipeline.issue_metadata(LEGACY_ARCHIVE_DATE, [PAPER]),
                 "report_date": str(LEGACY_ARCHIVE_DATE)}
        pipeline.write_json(self.state, newer)
        with patch.object(pipeline, "run_script") as run_script:
            pipeline.run(self.args)
        run_script.assert_not_called()
        pipeline.set_output.assert_called_once_with(source_date=SOURCE_DATE, result="waiting")
        self.assertEqual(pipeline.read_json(self.state), newer)

    def test_scheduled_fallback_keeps_the_first_published_issue(self):
        self.args.scheduled_date = LEGACY_ARCHIVE_DATE
        pipeline.write_json(self.state, {
            **pipeline.issue_metadata(SOURCE_DATE, [PAPER]), "report_date": str(LEGACY_ARCHIVE_DATE),
        })
        report = self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html"
        report.write_text("published edition", encoding="utf-8")
        with patch.object(pipeline, "run_script") as run_script:
            pipeline.run(self.args)
        run_script.assert_not_called()
        self.assert_publication_output(SOURCE_DATE, LEGACY_ARCHIVE_DATE, already_published=True)
        pipeline.set_output.assert_called_with(result="unchanged")
        self.assertEqual(report.read_text(encoding="utf-8"), "published edition")
        self.assertEqual(self.index.read_text(encoding="utf-8"), "previous index")
        self.assertEqual(pipeline.read_json(self.state)["report_date"], str(SOURCE_DATE))
        self.assertEqual(pipeline.read_json(self.state)["archive_date"], str(LEGACY_ARCHIVE_DATE))

    def test_scheduled_check_publishes_when_todays_announcement_arrives(self):
        self.args.scheduled_date = SOURCE_DATE
        self.args.date = SOURCE_DATE
        with patch.object(pipeline, "generate_report", side_effect=self.generate) as generate_report:
            pipeline.run(self.args)
        self.assertEqual(generate_report.call_args.args[2:4], (SOURCE_DATE, SOURCE_DATE))
        self.assert_publication_output(SOURCE_DATE, SOURCE_DATE)
        pipeline.set_output.assert_called_with(result="generated")
        self.assertEqual(pipeline.read_json(self.state), {
            **pipeline.issue_metadata(SOURCE_DATE, [PAPER]),
            "report_date": str(SOURCE_DATE), "archive_date": str(SOURCE_DATE),
        })
        self.assertEqual((self.docs / f"daily_{SOURCE_DATE}.html").read_text(encoding="utf-8"), "new edition")

    def test_duplicate_updates_check_time_without_running_ai(self):
        metadata = pipeline.issue_metadata(SOURCE_DATE, [PAPER])
        pipeline.write_json(self.state, {
            **metadata, "report_date": str(SOURCE_DATE), "archive_date": str(LEGACY_ARCHIVE_DATE),
        })
        report = self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html"
        report.write_text("previous daily report", encoding="utf-8")

        def regenerate_index(script, flag, output_option, output_dir, time_option, timestamp, raw_dir):
            self.assertEqual((script, flag, output_option), ("generate_html.py", "--index-only", "--output-dir"))
            self.assertEqual(time_option, "--checked-at")
            self.assertTrue(timestamp.endswith("Z"))
            (output_dir / "index.html").write_text("checked index", encoding="utf-8")

        with patch.object(pipeline, "run_script", side_effect=regenerate_index) as run_script:
            pipeline.run(self.args)

        run_script.assert_called_once()
        self.assert_publication_output(SOURCE_DATE, LEGACY_ARCHIVE_DATE, already_published=True)
        self.assertEqual(self.index.read_text(encoding="utf-8"), "checked index")
        self.assertEqual(report.read_text(encoding="utf-8"), "previous daily report")
        self.assertEqual(self.tex.read_text(encoding="utf-8"), "previous TeX")

    def test_new_batch_preserves_legacy_url_and_uses_free_following_date(self):
        previous_source = date(2026, 11, 25)
        pipeline.write_json(self.state, {
            **pipeline.issue_metadata(previous_source, [PAPER]), "report_date": str(SOURCE_DATE),
        })
        previous_report = self.docs / f"daily_{SOURCE_DATE}.html"
        previous_report.write_text("distinct legacy edition", encoding="utf-8")
        with patch.object(pipeline, "generate_report", side_effect=self.generate) as generate_report:
            pipeline.run(self.args)
        self.assert_publication_output(SOURCE_DATE, LEGACY_ARCHIVE_DATE)
        self.assertEqual(generate_report.call_args.args[2:4], (LEGACY_ARCHIVE_DATE, SOURCE_DATE))
        self.assertEqual(previous_report.read_text(encoding="utf-8"), "distinct legacy edition")
        self.assertEqual(pipeline.read_json(self.state)["archive_date"], str(LEGACY_ARCHIVE_DATE))

    def test_rejects_unknown_and_already_occupied_fallback_paths(self):
        conflicting = self.docs / f"daily_{SOURCE_DATE}.html"
        conflicting.write_text("unrelated archived edition", encoding="utf-8")
        fallback = self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html"
        fallback.write_text("another archived edition", encoding="utf-8")
        with patch.object(pipeline, "generate_report") as generate_report:
            with self.assertRaisesRegex(ValueError, f"{SOURCE_DATE} 与已有归档冲突"):
                pipeline.run(self.args)
            pipeline.write_json(self.state, {
                **pipeline.issue_metadata(date(2026, 11, 25), [PAPER]), "report_date": str(SOURCE_DATE),
            })
            with self.assertRaisesRegex(ValueError, f"{LEGACY_ARCHIVE_DATE} 与已有归档冲突"):
                pipeline.run(self.args)
        generate_report.assert_not_called()
        self.assertEqual(conflicting.read_text(encoding="utf-8"), "unrelated archived edition")
        self.assertEqual(fallback.read_text(encoding="utf-8"), "another archived edition")

    def test_same_source_correction_retains_legacy_archive_date(self):
        pipeline.write_json(self.state, {
            **pipeline.issue_metadata(SOURCE_DATE, [PAPER]), "report_date": str(LEGACY_ARCHIVE_DATE),
        })
        report = self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html"
        report.write_text("original edition", encoding="utf-8")
        corrected = {**PAPER, "id": "2611.12346"}
        self.fetch.return_value = SOURCE_DATE, {"math.AG": [corrected]}
        with patch.object(pipeline, "generate_report", side_effect=self.generate):
            pipeline.run(self.args)
        self.assert_publication_output(SOURCE_DATE, LEGACY_ARCHIVE_DATE, already_published=True)
        self.assertFalse((self.docs / f"daily_{SOURCE_DATE}.html").exists())
        self.assertEqual(report.read_text(encoding="utf-8"), "new edition")
        self.assertEqual(pipeline.read_json(self.state)["paper_signature"],
                         pipeline.issue_metadata(SOURCE_DATE, [corrected])["paper_signature"])

    def test_same_source_repairs_missing_report_without_becoming_a_new_publication(self):
        pipeline.write_json(self.state, {
            **pipeline.issue_metadata(SOURCE_DATE, [PAPER]), "report_date": str(LEGACY_ARCHIVE_DATE),
        })
        self.args.scheduled_date = SOURCE_DATE
        with patch.object(pipeline, "generate_report", side_effect=self.generate) as generate_report:
            pipeline.run(self.args)
        self.assert_publication_output(SOURCE_DATE, LEGACY_ARCHIVE_DATE, already_published=True)
        generate_report.assert_called_once()
        self.assertTrue((self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html").is_file())

    def test_cache_cannot_replace_latest_tex_when_tracker_is_missing(self):
        self.use_cache()
        (self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html").write_text("newer edition", encoding="utf-8")
        with patch.object(pipeline, "generate_report") as generate_report:
            with self.assertRaisesRegex(ValueError, "早于最新归档"):
                pipeline.run(self.args)
        generate_report.assert_not_called()
        self.assertEqual(self.tex.read_text(encoding="utf-8"), "previous TeX")
        self.assertFalse(self.state.exists())

    def test_untracked_archive_matches_paper_ids_in_same_or_following_date(self):
        self.use_cache()
        for archive_date in (SOURCE_DATE, LEGACY_ARCHIVE_DATE):
            with self.subTest(archive_date=archive_date):
                report = self.docs / f"daily_{archive_date}.html"
                report.write_text(f'<a href="https://arxiv.org/abs/{PAPER["id"]}">paper</a>', encoding="utf-8")
                with patch.object(pipeline, "run_script") as run_script:
                    pipeline.run(self.args)
                run_script.assert_not_called()
                self.assert_publication_output(SOURCE_DATE, archive_date, already_published=True)
                self.assertEqual(pipeline.read_json(self.state)["archive_date"], str(archive_date))
                self.state.unlink()
                report.unlink()

    def test_cache_preview_accepts_logical_date_and_never_reserves_production_path(self):
        self.use_cache()
        self.args.date = SOURCE_DATE
        self.args.test_mode = True
        existing = self.docs / f"daily_{SOURCE_DATE}.html"
        existing.write_text("distinct published edition", encoding="utf-8")
        with patch.object(pipeline, "generate_report", side_effect=self.generate) as generate_report:
            pipeline.run(self.args)
        self.assert_publication_output(SOURCE_DATE, SOURCE_DATE)
        self.assertEqual(generate_report.call_args.args[2:4], (SOURCE_DATE, SOURCE_DATE))
        pipeline.set_output.assert_called_with(result="test")
        self.fetch.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertEqual(existing.read_text(encoding="utf-8"), "distinct published edition")

    def test_empty_batch_distinguishes_its_archive_from_a_legacy_issue(self):
        self.args.scheduled_date = SOURCE_DATE
        self.fetch.return_value = SOURCE_DATE, {"math.AG": []}
        report = self.docs / f"daily_{SOURCE_DATE}.html"
        report.write_text("distinct legacy edition", encoding="utf-8")
        previous_source = date(2026, 11, 25)
        pipeline.write_json(self.state, {
            **pipeline.issue_metadata(previous_source, [PAPER]), "report_date": str(SOURCE_DATE),
        })

        def regenerate_index(script, flag, output_option, output_dir, *args, raw_dir):
            self.assertEqual((script, flag), ("generate_html.py", "--index-only"))

        with patch.object(pipeline, "run_script", side_effect=regenerate_index):
            pipeline.run(self.args)
        pipeline.set_output.assert_any_call(
            report_date=SOURCE_DATE, archive_date=SOURCE_DATE, source_date=SOURCE_DATE,
            paper_count=0, already_published="false",
        )
        pipeline.set_output.assert_called_with(result="unchanged")
        self.assertEqual(pipeline.read_json(self.state)["source_date"], str(previous_source))

    def test_tex_uses_logical_date_and_html_uses_archive_date(self):
        with patch.object(pipeline, "run_script") as run_script, patch.object(pipeline, "check_output") as check_output:
            tex = pipeline.generate_report(self.root, self.docs, LEGACY_ARCHIVE_DATE, SOURCE_DATE, [], False)
        run_script.assert_has_calls([
            call("generate_tex.py", "--date", SOURCE_DATE, raw_dir=self.root),
            call("generate_html.py", "--date", LEGACY_ARCHIVE_DATE, "--source-date", SOURCE_DATE,
                 "--output-dir", self.docs, raw_dir=self.root),
        ])
        self.assertEqual(tex.name, f"daily_feedback_{SOURCE_DATE}.tex")
        check_output.assert_any_call(self.docs / f"daily_{LEGACY_ARCHIVE_DATE}.html")

    def test_generation_failure_preserves_published_files(self):
        with patch.object(pipeline, "run_script", side_effect=subprocess.CalledProcessError(1, "AI")):
            with self.assertRaises(subprocess.CalledProcessError):
                pipeline.run(self.args)

        self.assertEqual(self.index.read_text(encoding="utf-8"), "previous index")
        self.assertEqual(self.tex.read_text(encoding="utf-8"), "previous TeX")
        self.assertFalse(self.state.exists())

    def test_rejects_cache_with_mismatched_papers(self):
        cache_dir = self.root / "cache"
        pipeline.write_json(cache_dir / pipeline.ISSUE_FILE, pipeline.issue_metadata(SOURCE_DATE, [PAPER]))
        pipeline.write_json(cache_dir / pipeline.PAPERS_FILE, [{**PAPER, "id": "2611.00000"}])
        self.args.cache_dir = cache_dir

        with self.assertRaisesRegex(ValueError, "源缓存与"):
            pipeline.run(self.args)

        self.fetch.assert_not_called()
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
