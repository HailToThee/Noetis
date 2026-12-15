"""跨论文段落索引：PDF-only 论文从 extract/page-*.txt 分块，并随 extract 更新失效缓存。"""
import tempfile
import unittest
from pathlib import Path

from noetis.library.library import Library
from noetis.library.passage_search import PassageIndex, passages, rank
from noetis.library.store import Workspace


class PdfPassageSearchTest(unittest.TestCase):
    def test_pdf_only_papers_are_chunked_from_cleaned_extract_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paper_dir = root / "pdfpaper"
            (paper_dir / "extract").mkdir(parents=True)
            (paper_dir / "paper.json").write_text(
                '{"meta": {"title_en": "PDF Only Paper"}, "blocks": []}', encoding="utf-8")
            (paper_dir / "extract" / "page-001.txt").write_text(
                "knowl-\nedge is useful. " + "long text " * 140, encoding="utf-8")
            (paper_dir / "extract" / "page-002.txt").write_text(
                "A unique quantum banana appears here.", encoding="utf-8")
            (paper_dir / "extract" / "page-001.chars.json").write_text("[]", encoding="utf-8")
            ws = Workspace(paper_dir)
            rows = list(passages(ws))
            self.assertGreaterEqual(len([row for row in rows if row.anchor == "page-1"]), 2)
            self.assertTrue(any(row.anchor == "page-1" and "knowledge" in row.text for row in rows))
            self.assertTrue(all(row.title == "PDF Only Paper" for row in rows))
            self.assertTrue(all(row.anchor.startswith("page-") for row in rows))
            self.assertFalse(any("long text" in row.text and len(row.text) > 950 for row in rows))

            index = PassageIndex()
            library = Library(root)
            indexed, missing = index.snapshot(library)
            self.assertEqual(missing, 0)
            hit = rank(indexed, "quantum banana")[0]
            self.assertEqual((hit["paper"], hit["anchor"]), ("pdfpaper", "page-2"))
            first_version = index._papers["pdfpaper"][0]
            before = index._papers["pdfpaper"][1]
            self.assertIs(index._papers["pdfpaper"][0], first_version)
            indexed_again, _ = index.snapshot(library)
            self.assertIs(index._papers["pdfpaper"][1], before)

            # 改动 extract 里的页面文字后，旧缓存失效并重新分块（即使不碰 paper.json/reader.json）。
            changed = paper_dir / "extract" / "page-002.txt"
            changed.write_text("A replacement zebra appears here.", encoding="utf-8")
            indexed, _ = index.snapshot(library)
            self.assertNotEqual(index._papers["pdfpaper"][0], first_version)
            self.assertTrue(any("zebra" in row.text for row in indexed))
            self.assertEqual(rank(indexed, "zebra atom")[0]["anchor"], "page-2")


if __name__ == "__main__":
    unittest.main()
