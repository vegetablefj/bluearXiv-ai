import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scripts import generate_html, qq_daily_report


class QQDailyReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.docs = Path(directory.name)
        self.edition = date(2026, 12, 1)
        self.selected = {
            "id": "2612.00001",
            "title": "Families of X < Y & Z",
            "authors": ["A. Author", "B. Author"],
            "categories": ["math.AG", "math.NT"],
            "comment": "设 $x<y$，这是一段完整的摘要。",
            "selected": True,
        }
        self.categories = {"math.AG": [self.selected], "math.QA": [], "others": [{"selected": False}]}
        self.report_path = self.docs / f"daily_{self.edition}.html"
        self.write_report(self.categories)

    def write_report(self, categories, head=""):
        counts = generate_html.generate_counter_section(categories)
        selected = generate_html.generate_selection_section(categories)
        self.report_path.write_text(
            f'<html><head>{head}</head><body>{counts}<section id="selection">'
            f"{selected}</section>{selected}</body></html>", encoding="utf-8"
        )

    def run_cli(self, *flags):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = qq_daily_report.main(["--date", str(self.edition), "--docs-dir", str(self.docs), *flags])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_preview_matches_report_and_never_sends(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(qq_daily_report, "send_group_messages") as send:
            code, text, error = self.run_cli()
        send.assert_not_called()
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(text.startswith("大家好喵, 今天是2026年12月1日喵!"))
        self.assertIn("一共有2篇新文章, 其中有1篇AG, 0篇QA, 1篇其他, 有1篇文章被精选了喵!", text)
        self.assertEqual(text.count("Families of X < Y & Z"), 1)
        self.assertIn("https://arxiv.org/abs/2612.00001\n1. Families of X < Y & Z", text)
        self.assertIn("作者 A. Author, B. Author\n分类 math.AG / math.NT\n摘要\n设 $x<y$", text)
        self.assertIn("http://bluearxiv.cn/daily_2026-12-01.html", text)
        self.assertTrue(text.rstrip().endswith(qq_daily_report.CLOSING))

    def test_send_requires_credentials_and_submits_opening_and_one_message_per_paper(self):
        second = {**self.selected, "id": "2612.00002", "title": "Second title", "comment": "第二篇摘要。"}
        self.write_report({"math.AG": [self.selected, second]})
        with patch.dict(os.environ, {}, clear=True), patch.object(qq_daily_report, "send_group_messages") as send:
            code, _, error = self.run_cli("--send")
            self.assertEqual(code, 1)
            self.assertIn("QQ_BOT_GROUP_OPENID", error)
            send.assert_not_called()
            os.environ.update(zip(qq_daily_report.QQ_ENV, ("123", "private-key", "group-id")))
            code, output, error = self.run_cli("--send")
        self.assertEqual((code, error), (0, ""))
        self.assertNotIn("private-key", output)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[:3], ("123", "private-key", "group-id"))
        opening, first, second = send.call_args.args[3]
        self.assertIn("下面是精选文章的信息喵!", opening)
        self.assertTrue(first.startswith("https://arxiv.org/abs/2612.00001\n1. Families of X < Y & Z\n"))
        self.assertTrue(second.startswith("https://arxiv.org/abs/2612.00002\n2. Second title\n"))
        self.assertIn("第二篇摘要。", second)
        self.assertTrue(second.endswith(qq_daily_report.CLOSING))

    def test_archive_alias_cannot_be_sent(self):
        self.write_report(self.categories, '<link rel="canonical" href="daily_2026-12-02.html">')
        with patch.object(qq_daily_report, "send_group_messages") as send:
            code, _, error = self.run_cli("--send")
        send.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("历史别名", error)

    def test_early_release_uses_send_date_in_greeting_and_edition_date_in_link(self):
        code, output, error = self.run_cli("--greeting-date", "2026-11-30")
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(output.startswith("大家好喵, 今天是2026年11月30日喵!"))
        self.assertIn("http://bluearxiv.cn/daily_2026-12-01.html", output)

    def test_lookup_uses_displayed_date_when_old_filename_belongs_to_another_day(self):
        original = self.report_path.read_text(encoding="utf-8")
        (self.docs / "daily_2026-12-02.html").write_text(original.replace(
            "<body>", '<body><time class="edition-date" datetime="2026-12-01">2026-12-01</time>'
        ), encoding="utf-8")
        self.report_path.write_text(original.replace(
            "<body>", '<body><time class="edition-date" datetime="2026-11-30">2026-11-30</time>'
        ), encoding="utf-8")
        code, output, error = self.run_cli()
        self.assertEqual((code, error), (0, ""))
        self.assertTrue(output.startswith("大家好喵, 今天是2026年12月1日喵!"))
        self.assertIn("http://bluearxiv.cn/daily_2026-12-02.html", output)

    def test_backfilled_date_loads_its_page_instead_of_the_legacy_link(self):
        original = self.report_path.read_text(encoding="utf-8")
        (self.docs / "daily_2026-12-01-backfill.html").write_text(original, encoding="utf-8")
        self.report_path.write_text(original.replace(
            "<body>", '<body><time class="edition-date" datetime="2026-11-30">2026-11-30</time>'
        ), encoding="utf-8")
        code, output, error = self.run_cli()
        self.assertEqual((code, error), (0, ""))
        self.assertIn("http://bluearxiv.cn/daily_2026-12-01-backfill.html", output)

    def test_no_new_articles_requires_an_explicit_flag(self):
        self.report_path.unlink()
        code, output, error = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("daily_2026-12-01.html", error)
        code, output, error = self.run_cli("--no-new-articles")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(output.splitlines(), [
            "大家好喵, 今天是2026年12月1日喵!",
            "今天arXiv没有新文章喵, 大家继续睡大觉喵!",
        ])

    def test_edition_without_features_sends_statistics_only(self):
        self.write_report({"math.AG": [{"selected": False}]})
        report = qq_daily_report.load_report(self.docs, self.edition)
        (message,) = qq_daily_report.render_messages(self.edition, report)
        self.assertIn("一共有1篇新文章, 其中有1篇AG, 其中没有精选文章, 大家继续睡大觉喵!", message)
        self.assertNotIn("下面是精选文章的信息喵!", message)

    def test_long_abstract_keeps_one_paper_message_and_indicates_excerpt(self):
        abstract = "长摘要🙂" * 700
        self.write_report({"math.AG": [{**self.selected, "comment": abstract}]})
        report = qq_daily_report.load_report(self.docs, self.edition)
        opening, paper, closing = qq_daily_report.render_messages(self.edition, report)
        self.assertIn("http://bluearxiv.cn/daily_2026-12-01.html", opening)
        self.assertTrue(paper.startswith("https://arxiv.org/abs/2612.00001\n"))
        self.assertLessEqual(len(paper.encode("utf-8")), qq_daily_report.MESSAGE_BUDGET_BYTES)
        excerpt = paper.split("\n摘要\n", 1)[1].removesuffix("…（完整摘要见当期日报）")
        self.assertTrue(abstract.startswith(excerpt))
        self.assertIn("完整摘要见当期日报", paper)
        self.assertEqual(closing, qq_daily_report.CLOSING)


if __name__ == "__main__":
    unittest.main()
