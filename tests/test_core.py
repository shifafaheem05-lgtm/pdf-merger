import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from pdf_merger import (PdfToolError, extract, info, merge, merge_folder,
                        parse_page_ranges, rotate, split)
from pdf_merger.cli import main
from pdf_merger.core import natural_key, split_spec


def make_pdf(path, widths, password=None):
    """Create a PDF whose page i has width widths[i]; width acts as the page's identity."""
    w = PdfWriter()
    for width in widths:
        w.add_blank_page(width=width, height=100)
    if password:
        w.encrypt(password)
    with open(path, "wb") as fh:
        w.write(fh)
    return Path(path)


def widths(path):
    return [round(float(p.mediabox.width)) for p in PdfReader(str(path)).pages]


class RangeTests(unittest.TestCase):
    def test_valid_specs(self):
        self.assertEqual(parse_page_ranges("1-3", 5), [0, 1, 2])
        self.assertEqual(parse_page_ranges("2,4", 5), [1, 3])
        self.assertEqual(parse_page_ranges("4-", 6), [3, 4, 5])
        self.assertEqual(parse_page_ranges("-2", 6), [0, 1])
        self.assertEqual(parse_page_ranges("all", 3), [0, 1, 2])
        self.assertEqual(parse_page_ranges("3,1", 3), [2, 0])  # order kept

    def test_invalid_specs(self):
        for spec in ["0", "6", "3-1", "a", "1,,2", "-", "1-9", "2--3"]:
            with self.assertRaises(PdfToolError, msg=spec):
                parse_page_ranges(spec, 5)

    def test_split_spec_handles_windows_drive(self):
        self.assertEqual(split_spec("a.pdf:1-3"), (Path("a.pdf"), "1-3"))
        self.assertEqual(split_spec(r"C:\docs\a.pdf"), (Path(r"C:\docs\a.pdf"), None))
        self.assertEqual(split_spec(r"C:\docs\a.pdf:2,4"), (Path(r"C:\docs\a.pdf"), "2,4"))

    def test_natural_sort(self):
        names = [Path("f10.pdf"), Path("f2.pdf"), Path("f1.pdf")]
        self.assertEqual([p.name for p in sorted(names, key=natural_key)], ["f1.pdf", "f2.pdf", "f10.pdf"])


class OperationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.a = make_pdf(self.d / "a.pdf", [200, 210, 220])
        self.b = make_pdf(self.d / "b.pdf", [300, 310])

    def tearDown(self):
        self._tmp.cleanup()

    def test_merge_order_and_bookmarks(self):
        out = self.d / "out.pdf"
        r = merge([self.b, self.a], out)
        self.assertEqual(r, {"files": 2, "pages": 5})
        self.assertEqual(widths(out), [300, 310, 200, 210, 220])
        titles = [o.title for o in PdfReader(str(out)).outline]
        self.assertEqual(titles, ["b", "a"])

    def test_merge_with_page_ranges(self):
        out = self.d / "out.pdf"
        merge([f"{self.a}:2-3", f"{self.b}:1"], out)
        self.assertEqual(widths(out), [210, 220, 300])

    def test_merge_needs_two_files(self):
        with self.assertRaises(PdfToolError):
            merge([self.a], self.d / "o.pdf")

    def test_refuses_overwrite_and_input_clobber(self):
        out = self.d / "out.pdf"
        merge([self.a, self.b], out)
        with self.assertRaises(PdfToolError):
            merge([self.a, self.b], out)  # exists
        merge([self.a, self.b], out, overwrite=True)
        with self.assertRaises(PdfToolError):
            merge([self.a, self.b], self.a, overwrite=True)  # would destroy an input

    def test_merge_folder_sorted_and_skips_output(self):
        folder = self.d / "docs"; folder.mkdir()
        make_pdf(folder / "p10.pdf", [500]); make_pdf(folder / "p2.pdf", [400]); make_pdf(folder / "p1.pdf", [300])
        out = folder / "merged.pdf"
        merge_folder(folder, out)
        self.assertEqual(widths(out), [300, 400, 500])
        merge_folder(folder, out, overwrite=True)  # merged.pdf itself is not re-merged
        self.assertEqual(widths(out), [300, 400, 500])

    def test_split(self):
        files = split(self.a, self.d / "parts", every=2)
        self.assertEqual([f.name for f in files], ["a_part01.pdf", "a_part02.pdf"])
        self.assertEqual(widths(files[0]), [200, 210])
        self.assertEqual(widths(files[1]), [220])
        with self.assertRaises(PdfToolError):
            split(self.a, self.d / "parts", every=2)  # exists
        with self.assertRaises(PdfToolError):
            split(self.a, self.d / "x", every=0)

    def test_extract(self):
        out = self.d / "e.pdf"
        self.assertEqual(extract(self.a, out, "3,1"), 2)
        self.assertEqual(widths(out), [220, 200])
        with self.assertRaises(PdfToolError):
            extract(self.a, self.d / "e2.pdf", "9")

    def test_rotate(self):
        out = self.d / "r.pdf"
        self.assertEqual(rotate(self.a, out, 90, pages="1"), 1)
        rotations = [p.get("/Rotate", 0) for p in PdfReader(str(out)).pages]
        self.assertEqual(rotations, [90, 0, 0])
        with self.assertRaises(PdfToolError):
            rotate(self.a, self.d / "r2.pdf", 45)

    def test_info(self):
        i = info(self.a)
        self.assertEqual((i["pages"], i["page_size_points"]), (3, (200, 100)))

    def test_encrypted(self):
        enc = make_pdf(self.d / "enc.pdf", [250], password="secret")
        with self.assertRaises(PdfToolError):
            info(enc)
        with self.assertRaises(PdfToolError):
            info(enc, password="wrong")
        self.assertEqual(info(enc, password="secret")["pages"], 1)

    def test_bad_inputs(self):
        (self.d / "fake.pdf").write_text("this is not a pdf")
        for bad in [self.d / "missing.pdf", self.d / "fake.pdf", self.d / "notes.txt"]:
            (self.d / "notes.txt").write_text("x")
            with self.assertRaises(PdfToolError, msg=str(bad)):
                info(bad)


class CliTests(unittest.TestCase):
    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            a = make_pdf(d / "a.pdf", [200, 210]); b = make_pdf(d / "b.pdf", [300])
            out = d / "m.pdf"
            self.assertEqual(main(["merge", str(a), str(b), "-o", str(out)]), 0)
            self.assertEqual(widths(out), [200, 210, 300])
            self.assertEqual(main(["info", str(out)]), 0)
            self.assertEqual(main(["merge", str(a), str(b), "-o", str(out)]), 1)  # exists
            self.assertEqual(main(["extract", str(out), "-p", "99", "-o", str(d / "x.pdf")]), 1)


if __name__ == "__main__":
    unittest.main()
