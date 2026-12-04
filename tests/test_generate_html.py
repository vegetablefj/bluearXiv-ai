import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from scripts import generate_html


class DailyReportTests(unittest.TestCase):
    def test_linked_counts_and_inline_selected_summary_keep_archive_metadata(self):
        selected = {
            "id": "2612.00001",
            "title": "Example theorem",
            "authors": ["A. Author"],
            "categories": ["math.AG"],
            "comment": "结论 $x<y$ 与备注 <文本>。",
            "selected": True,
        }
        other = {
            **selected,
            "id": "2612.00002",
            "categories": ["math.NT"],
            "comment": "API错误: request timed out",
            "selected": False,
        }
        categories = {"math.AG": [selected], "math.RT": [], "others": [other]}

        with tempfile.TemporaryDirectory() as temporary:
            docs = Path(temporary)
            with patch.object(generate_html, "load_categorized_papers", return_value=categories):
                self.assertTrue(generate_html.generate_daily_html("2026-12-01", source_date="2026-11-30", output_dir=docs))
            page = BeautifulSoup((docs / "daily_2026-12-01.html").read_text(encoding="utf-8"), "html.parser")
            archive = generate_html.scan_existing_daily_files(docs)

        counters = {
            item.select_one(".counter-category").get_text(strip=True): item
            for item in page.select("#counter .counter-item")
        }
        for label, anchor in {"math.AG": "math-AG", "others": "others", "总计": "papers"}.items():
            self.assertEqual(counters[label].name, "a")
            self.assertEqual(counters[label]["href"], f"#{anchor}")
            self.assertIsNotNone(page.find(id=anchor))
        self.assertEqual(counters["math.RT"].name, "div")
        self.assertEqual(counters["math.RT"].select_one(".counter-value").get_text(strip=True), "0")

        featured_card = page.select_one("#selection .paper-item")
        featured_summary = featured_card.select_one("details.paper-comment")
        full_card = page.find(id="paper-2612.00001")
        self.assertEqual(len(page.find_all(id="paper-2612.00001")), 1)
        self.assertEqual(featured_summary, full_card.select_one("details.paper-comment"))
        self.assertEqual(featured_summary.summary.get_text(strip=True), "摘要")
        self.assertEqual(featured_summary.div.get_text(strip=True), selected["comment"])
        self.assertIsNone(featured_summary.div.find())
        self.assertNotIn("open", featured_summary.attrs)
        self.assertEqual(featured_card.select_one("a")["href"], "https://arxiv.org/abs/2612.00001")
        unavailable = page.find(id="paper-2612.00002").select_one("details.paper-comment > div")
        self.assertEqual(unavailable.get_text(strip=True), "摘要暂不可用。")

        self.assertEqual(page.select_one(".edition-date")["datetime"], "2026-11-30")
        self.assertEqual(archive[0]["date"].isoformat(), "2026-11-30")
        self.assertEqual(archive[0]["filename"], "daily_2026-12-01.html")
        self.assertEqual(archive[0]["total_papers"], 2)
        self.assertEqual(archive[0]["category_counts"], {"math.AG": 1, "math.RT": 0, "others": 1})
        self.assertEqual(archive[0]["featured_papers"], {"2612.00001": ("Example theorem", "A. Author")})


if __name__ == "__main__":
    unittest.main()
