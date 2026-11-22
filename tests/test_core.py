import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from pdf_merger import (MergeInput, PdfToolError, extract, info, merge, merge_folder,
                        parse_page_ranges, rotate, split)
from pdf_merger.cli import main
from pdf_merger.core import natural_key, split_spec


def make_pdf(path, widths, password=None, owner_only=False):
    """Create a PDF whose page i has width widths[i]; width acts as the page's identity."""
    w = PdfWriter()
    for width in widths:
        w.add_blank_page(width=width, height=100)
    if owner_only:  # opens without a password (empty user password)
        w.encrypt("", owner_password="owner")
    elif password:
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


class RegressionTests(unittest.TestCase):
    """One test per bug found during the Phase-1 audit."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.a = make_pdf(self.d / "a.pdf", [200, 210, 220])
        self.b = make_pdf(self.d / "b.pdf", [300, 310])

    def tearDown(self):
        self._tmp.cleanup()

    def test_owner_locked_pdf_opens_without_password(self):
        locked = make_pdf(self.d / "locked.pdf", [250, 260], owner_only=True)
        self.assertEqual(info(locked)["pages"], 2)
        out = self.d / "m.pdf"
        merge([locked, self.a], out)
        self.assertEqual(widths(out), [250, 260, 200, 210, 220])

    def test_merge_folder_accepts_uppercase_extension(self):
        folder = self.d / "up"; folder.mkdir()
        make_pdf(folder / "X1.PDF", [100]); make_pdf(folder / "X2.PDF", [110])
        out = self.d / "out.pdf"
        self.assertEqual(merge_folder(folder, out)["files"], 2)
        self.assertEqual(widths(out), [100, 110])

    def test_split_failure_leaves_nothing_behind(self):
        parts = self.d / "parts"; parts.mkdir()
        (parts / "a_part02.pdf").write_text("EXISTING")
        with self.assertRaises(PdfToolError):
            split(self.a, parts, every=1)
        self.assertEqual(sorted(p.name for p in parts.iterdir()), ["a_part02.pdf"])
        self.assertEqual((parts / "a_part02.pdf").read_text(), "EXISTING")

    def test_output_that_is_a_directory_is_a_clean_error(self):
        target = self.d / "dir.pdf"; target.mkdir()
        with self.assertRaises(PdfToolError):
            merge([self.a, self.b], target, overwrite=True)
        self.assertEqual(main(["merge", str(self.a), str(self.b), "-o", str(target), "--force"]), 1)

    def test_failed_merge_creates_no_folders(self):
        with self.assertRaises(PdfToolError):
            merge([self.a, self.d / "nope.pdf"], self.d / "newdir" / "sub" / "o.pdf")
        self.assertFalse((self.d / "newdir").exists())

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        out = self.d / "out.pdf"
        merge([self.a, self.b], out)
        self.assertEqual([p.name for p in self.d.glob(".pdfmerger-*")], [])
        # a failing write must keep the previous good file intact
        before = out.read_bytes()
        with self.assertRaises(PdfToolError):
            merge([self.a, self.d / "nope.pdf"], out, overwrite=True)
        self.assertEqual(out.read_bytes(), before)

    def test_version_flag(self):
        with self.assertRaises(SystemExit) as cm:
            main(["--version"])
        self.assertEqual(cm.exception.code, 0)

    def test_per_input_password_and_title(self):
        enc = make_pdf(self.d / "enc.pdf", [250], password="s3cret")
        out = self.d / "m.pdf"
        merge([MergeInput(self.a), MergeInput(enc, None, "s3cret", "Secret part")], out)
        self.assertEqual([o.title for o in PdfReader(str(out)).outline], ["a", "Secret part"])

    def test_max_pages_limit(self):
        with self.assertRaises(PdfToolError):
            merge([self.a, self.b], self.d / "o.pdf", max_pages=4)
        with self.assertRaises(PdfToolError):
            split(self.a, self.d / "s", max_pages=2)
        with self.assertRaises(PdfToolError):
            extract(self.a, self.d / "e.pdf", "1-3", max_pages=2)
        with self.assertRaises(PdfToolError):
            rotate(self.a, self.d / "r.pdf", 90, max_pages=2)

    def test_cli_split_rotate_and_errors(self):
        out = self.d / "r.pdf"
        self.assertEqual(main(["rotate", str(self.a), "-r", "180", "-o", str(out)]), 0)
        self.assertEqual(main(["split", str(self.a), "-d", str(self.d / "sp"), "--every", "2"]), 0)
        self.assertEqual(main(["split", str(self.a), "-d", str(self.d / "sp"), "--every", "2"]), 1)
        self.assertEqual(main(["info", str(self.d / "missing.pdf")]), 1)



class HardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.a = make_pdf(self.d / "a.pdf", [200, 210, 220])
        self.b = make_pdf(self.d / "b.pdf", [300])
        self.enc = make_pdf(self.d / "enc.pdf", [250], password="secret")

    def tearDown(self):
        self._tmp.cleanup()

    def test_ranges_ascii_digits_only_and_spaces_around_hyphen(self):
        self.assertEqual(parse_page_ranges("1 - 3", 5), [0, 1, 2])
        self.assertEqual(parse_page_ranges("3 -", 5), [2, 3, 4])
        for spec in ["\uff11", "\u0663", "\u00b2"]:  # full-width, Arabic-Indic, superscript
            with self.assertRaises(PdfToolError, msg=spec):
                parse_page_ranges(spec, 5)

    def test_warns_when_encrypted_input_gives_plain_output(self):
        with self.assertLogs("pdf_merger", level="WARNING") as cm:
            extract(self.enc, self.d / "plain.pdf", "1", password="secret")
        self.assertIn("NOT be encrypted", cm.output[0])
        self.assertFalse(PdfReader(str(self.d / "plain.pdf")).is_encrypted)

    def test_info_on_encrypted_does_not_warn(self):
        with self.assertNoLogs("pdf_merger", level="WARNING"):
            info(self.enc, password="secret")

    def test_max_pages_limit(self):
        with self.assertRaises(PdfToolError):
            merge([self.a, self.b], self.d / "o.pdf", max_pages=3)
        self.assertFalse((self.d / "o.pdf").exists())
        self.assertEqual(merge([self.a, self.b], self.d / "o.pdf", max_pages=4)["pages"], 4)


class CliHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.a = make_pdf(self.d / "a.pdf", [200, 210])
        self.enc = make_pdf(self.d / "enc.pdf", [250], password="secret")

    def tearDown(self):
        self._tmp.cleanup()

    def test_password_from_environment(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"PDF_MERGER_PASSWORD": "secret"}):
            self.assertEqual(main(["info", str(self.enc)]), 0)
        with mock.patch.dict(os.environ, {"PDF_MERGER_PASSWORD": "wrong"}):
            self.assertEqual(main(["info", str(self.enc)]), 1)

    def test_ask_password_prompt(self):
        from unittest import mock
        with mock.patch("getpass.getpass", return_value="secret"):
            self.assertEqual(main(["info", str(self.enc), "--ask-password"]), 0)

    def test_max_pages_flag_and_every_subcommand(self):
        out = self.d / "m.pdf"
        self.assertEqual(main(["merge", str(self.a), str(self.a), "-o", str(out), "--max-pages", "3"]), 1)
        self.assertEqual(main(["merge", str(self.a), str(self.a), "-o", str(out)]), 0)
        self.assertEqual(main(["split", str(out), "-d", str(self.d / "parts"), "--every", "3"]), 0)
        self.assertEqual(main(["rotate", str(out), "-r", "90", "-p", "1", "-o", str(self.d / "r.pdf")]), 0)
        self.assertEqual(main(["merge-folder", str(self.d / "parts"), "-o", str(self.d / "mf.pdf")]), 0)
        self.assertEqual(main(["extract", str(out), "-p", "2-3", "-o", str(self.d / "e.pdf")]), 0)

    def test_output_is_directory_gives_clean_error(self):
        (self.d / "dir.pdf").mkdir()
        self.assertEqual(main(["extract", str(self.a), "-p", "1", "-o", str(self.d / "dir.pdf"), "--force"]), 1)

if __name__ == "__main__":
    unittest.main()
