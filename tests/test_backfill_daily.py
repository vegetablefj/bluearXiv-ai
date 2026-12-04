import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scripts import backfill_daily as backfill
from scripts import generate_html


DAY = date(2026, 12, 2)
LATEST = date(2026, 12, 4)
LAST_CHECK = "2026-12-04T06:08:30+00:00"
PAPER = {
    "id": "2612.12345",
    "title": "Backfilled paper",
    "abstract": "An abstract.",
    "authors": ["A. Author"],
    "categories": ["math.AG"],
    "selected": True,
    "comment": "摘要。",
}


class BackfillTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = Path(contexts.enter_context(tempfile.TemporaryDirectory()))
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.state = self.root / "data" / "pipeline_state.json"
        self.tex = self.root / "latest.tex"
        self.tex.write_text("Existing TeX", encoding="utf-8")
        self.index = self.docs / "index.html"
        self.index.write_text(f'<time datetime="{LAST_CHECK}" data-last-check></time>', encoding="utf-8")
        self.archive = self.docs / "daily_2026-12-05.html"
        self.archive.write_text(self.html(LATEST, "2612.23456", "Latest paper"), encoding="utf-8")
        backfill.write_json(self.state, {
            "source_date": LATEST.isoformat(),
            "report_date": LATEST.isoformat(),
            "archive_date": "2026-12-05",
        })
        contexts.enter_context(patch.multiple(backfill, DOCS=self.docs, STATE_FILE=self.state))
        self.papers = [{**PAPER, "id": f"2612.{12345 + index}"} for index in range(4)]
        self.fetch = contexts.enter_context(
            patch.object(backfill, "fetch_historical_issue", return_value=(DAY, {"math.AG": self.papers})),
        )
        self.generate = contexts.enter_context(patch.object(backfill, "generate_report", side_effect=self.generate_report))
        contexts.enter_context(patch.object(backfill, "run_script", side_effect=self.regenerate_index))
        self.outputs = contexts.enter_context(patch.object(backfill, "set_output"))
        self.args = Namespace(date=DAY, artifact_dir=self.root / "artifacts", test_mode=False)

    def html(self, day, identifier, title):
        counters = generate_html.generate_counter_section({"math.AG": [PAPER]})
        selected = generate_html.generate_selection_section({
            "math.AG": [{**PAPER, "id": identifier, "title": title}],
        })
        label = f'<p class="source-date"><time datetime="{day}">{day}</time></p>' if day else ""
        return f"{label}{counters}{selected}"

    def regenerate_index(self, script, flag, output_option, directory, *, raw_dir):
        self.assertEqual((script, flag, output_option), ("generate_html.py", "--index-only", "--output-dir"))
        self.assertTrue(generate_html.generate_index_html(output_dir=directory))

    def generate_report(self, raw_dir, docs, archive_date, source_date, checked_at_args, test_mode):
        self.assertEqual((archive_date, source_date, checked_at_args), (DAY, DAY, []))
        papers = self.papers[:3] if test_mode else self.papers
        categories = {"math.AG": papers}
        backfill.write_json(raw_dir / "all_papers_feedback.json", papers)
        backfill.write_json(raw_dir / "categorized_papers.json", categories)
        tex = raw_dir / f"daily_feedback_{source_date}.tex"
        tex.write_text("History TeX", encoding="utf-8")
        with patch.object(generate_html, "load_categorized_papers", return_value=categories):
            self.assertTrue(generate_html.generate_daily_html(str(archive_date), source_date=str(source_date), output_dir=docs))
        self.assertTrue(generate_html.generate_index_html(output_dir=docs))
        return tex

    def protect_files(self):
        return {path: path.read_bytes() for path in (self.archive, self.state, self.tex)}

    def assert_files_unchanged(self, files):
        for path, content in files.items():
            self.assertEqual(path.read_bytes(), content, path.name)

    def test_collision_publishes_fallback_and_preserves_current_edition(self):
        previous = self.docs / f"daily_{DAY}.html"
        previous.write_text(self.html(date(2026, 12, 1), "2611.13579", "Earlier paper"), encoding="utf-8")
        protected = {**self.protect_files(), previous: previous.read_bytes()}

        backfill.run(self.args)

        self.assert_files_unchanged(protected)
        name = f"daily_{DAY}-backfill.html"
        report = self.docs / name
        self.assertIn("Backfilled paper", report.read_text(encoding="utf-8"))
        self.assertEqual((self.args.artifact_dir / "docs" / name).read_bytes(), report.read_bytes())
        index = self.index.read_text(encoding="utf-8")
        self.assertIn(f'href="{name}"', index)
        self.assertIn(f'href="{self.archive.name}">', index)
        self.assertIn(f'datetime="{LAST_CHECK}" data-last-check', index)
        self.outputs.assert_called_once_with(
            result="backfilled", report_date=DAY, source_date=DAY, report_filename=name, paper_count=4,
        )

    def test_preview_only_writes_the_artifact(self):
        protected = {**self.protect_files(), self.index: self.index.read_bytes()}
        self.args.test_mode = True

        backfill.run(self.args)

        self.assert_files_unchanged(protected)
        name = f"daily_{DAY}.html"
        self.assertFalse((self.docs / name).exists())
        preview = self.args.artifact_dir / "docs" / name
        report = preview.read_text(encoding="utf-8")
        self.assertIn('<div class="counter-value">3</div>', report)
        self.assertNotIn("2612.12348", report)
        self.outputs.assert_called_once_with(
            result="test", report_date=DAY, source_date=DAY, report_filename=name, paper_count=4,
        )

    def test_duplicate_source_or_legacy_paper_set_stops_before_generation(self):
        legacy = self.docs / "daily_2026-12-03.html"
        legacy.write_text(self.html(DAY, "2612.77777", "Published report"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已有日报"):
            backfill.run(self.args)

        legacy.write_text(
            "".join(f'<a href="https://arxiv.org/abs/{paper["id"]}">Paper</a>' for paper in self.papers),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "已经归档"):
            backfill.run(self.args)
        self.generate.assert_not_called()
        self.outputs.assert_not_called()

    def test_rejects_latest_date_or_mismatched_fetch(self):
        self.args.date = LATEST
        with self.assertRaisesRegex(ValueError, "必须早于"):
            backfill.run(self.args)
        self.fetch.assert_not_called()

        self.args.date = DAY
        self.fetch.return_value = LATEST, {"math.AG": self.papers}
        with self.assertRaisesRegex(ValueError, "与请求的"):
            backfill.run(self.args)
        self.generate.assert_not_called()

    def test_failed_regeneration_leaves_existing_publication_intact(self):
        protected = {**self.protect_files(), self.index: self.index.read_bytes()}
        backfill.run_script.side_effect = subprocess.CalledProcessError(1, "generate_html.py")
        with self.assertRaises(subprocess.CalledProcessError):
            backfill.run(self.args)
        self.assert_files_unchanged(protected)
        self.assertFalse((self.docs / f"daily_{DAY}.html").exists())
        self.assertFalse(self.args.artifact_dir.exists())
        self.outputs.assert_not_called()

    def test_newer_index_from_another_run_is_preserved(self):
        original_index = self.index.read_bytes()
        original_state = self.state.read_bytes()
        self.index.write_text("another run wrote an index", encoding="utf-8")
        staged_page = self.root / "staged.html"
        staged_index = self.root / "index.html"
        staged_page.write_text("historical edition", encoding="utf-8")
        staged_index.write_text("historical index", encoding="utf-8")
        live_page = self.docs / f"daily_{DAY}.html"

        with self.assertRaisesRegex(ValueError, "最新日报有变化"):
            backfill.publish_files(staged_page, live_page, staged_index, original_index, original_state)

        self.assertFalse(live_page.exists())
        self.assertEqual(self.index.read_text(encoding="utf-8"), "another run wrote an index")


if __name__ == "__main__":
    unittest.main()
