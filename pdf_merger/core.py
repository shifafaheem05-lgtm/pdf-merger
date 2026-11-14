"""PDF operations built on pypdf.  All page numbers shown to users are 1-based."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError


class PdfToolError(Exception):
    """A problem the user can fix (bad path, bad page range, wrong password...)."""


# ---------------------------------------------------------------- helpers
def natural_key(path: Path):
    """Sort 'file2.pdf' before 'file10.pdf'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def parse_page_ranges(spec: str, total: int) -> List[int]:
    """Turn '1-3,5,8-' into 0-based indexes [0,1,2,4,7,...] for a document of `total` pages.

    Supported: single pages (5), ranges (2-4), open ends (7-  or  -3), and 'all'.
    Order and repeats are kept, so '3,1' reorders pages.
    """
    if total < 1:
        raise PdfToolError("the document has no pages")
    spec = spec.strip().lower()
    if spec in ("", "all"):
        return list(range(total))

    pages: List[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise PdfToolError(f"empty item in page range '{spec}'")
        if re.fullmatch(r"\d+", part):
            start = end = int(part)
        elif re.fullmatch(r"\d*-\d*", part) and part != "-":
            a, b = part.split("-")
            start = int(a) if a else 1
            end = int(b) if b else total
        else:
            raise PdfToolError(f"invalid page range '{part}'")
        if start < 1 or end < 1:
            raise PdfToolError("page numbers start at 1")
        if start > end:
            raise PdfToolError(f"range '{part}' goes backwards")
        if end > total:
            raise PdfToolError(f"page {end} does not exist (the document has {total} pages)")
        pages.extend(range(start - 1, end))
    return pages


_RANGE_SUFFIX = re.compile(r"^[\d,\-\s]+$|^all$", re.I)


def split_spec(arg: str) -> Tuple[Path, Optional[str]]:
    """'report.pdf:1-3' -> (Path('report.pdf'), '1-3').  Windows drive letters are safe."""
    if ":" in arg:
        head, tail = arg.rsplit(":", 1)
        if _RANGE_SUFFIX.match(tail.strip()) and head:
            return Path(head), tail.strip()
    return Path(arg), None


def open_pdf(path, password: Optional[str] = None) -> PdfReader:
    path = Path(path)
    if not path.is_file():
        raise PdfToolError(f"file not found: {path}")
    if path.suffix.lower() != ".pdf":
        raise PdfToolError(f"not a PDF file: {path}")
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            if not password:
                raise PdfToolError(f"{path.name} is password protected (use --password)")
            if reader.decrypt(password) == 0:
                raise PdfToolError(f"wrong password for {path.name}")
        _ = len(reader.pages)  # force parsing so broken files fail here
        return reader
    except PdfToolError:
        raise
    except (PdfReadError, OSError, ValueError) as exc:
        raise PdfToolError(f"cannot read {path.name}: {exc}") from None


def _check_output(output, inputs: Iterable[Path], overwrite: bool) -> Path:
    output = Path(output)
    if output.suffix.lower() != ".pdf":
        raise PdfToolError("output file must end with .pdf")
    for src in inputs:
        if output.resolve() == Path(src).resolve():
            raise PdfToolError("output file would overwrite an input file")
    if output.exists() and not overwrite:
        raise PdfToolError(f"{output} already exists (use --force to overwrite)")
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def _save(writer: PdfWriter, output: Path) -> None:
    with open(output, "wb") as fh:
        writer.write(fh)


# ---------------------------------------------------------------- operations
def merge(inputs: Sequence, output, bookmarks: bool = True, overwrite: bool = False,
          password: Optional[str] = None) -> Dict[str, int]:
    """Merge PDFs in the given order. An input may carry a page range: 'a.pdf:1-3'."""
    if len(inputs) < 2:
        raise PdfToolError("give at least two PDF files to merge")
    parsed = [split_spec(str(i)) if not isinstance(i, tuple) else i for i in inputs]
    output = _check_output(output, [p for p, _ in parsed], overwrite)

    writer = PdfWriter()
    for path, spec in parsed:
        reader = open_pdf(path, password)
        indexes = parse_page_ranges(spec or "all", len(reader.pages))
        first_page = len(writer.pages)
        for i in indexes:
            writer.add_page(reader.pages[i])
        if bookmarks:
            writer.add_outline_item(path.stem, first_page)
    _save(writer, output)
    return {"files": len(parsed), "pages": len(writer.pages)}


def merge_folder(folder, output, bookmarks: bool = True, overwrite: bool = False,
                 password: Optional[str] = None) -> Dict[str, int]:
    folder = Path(folder)
    if not folder.is_dir():
        raise PdfToolError(f"folder not found: {folder}")
    output_path = Path(output)
    files = sorted((p for p in folder.glob("*.pdf") if p.resolve() != output_path.resolve()),
                   key=natural_key)
    if len(files) < 2:
        raise PdfToolError(f"need at least two PDF files in {folder} (found {len(files)})")
    return merge([(f, None) for f in files], output, bookmarks, overwrite, password)


def split(input_pdf, out_dir, every: int = 1, overwrite: bool = False,
          password: Optional[str] = None) -> List[Path]:
    """Cut a PDF into parts of `every` pages each: name_part01.pdf, name_part02.pdf ..."""
    if every < 1:
        raise PdfToolError("--every must be at least 1")
    reader = open_pdf(input_pdf, password)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(input_pdf).stem
    total = len(reader.pages)
    width = max(2, len(str(-(-total // every))))

    outputs: List[Path] = []
    for n, start in enumerate(range(0, total, every), start=1):
        target = out_dir / f"{stem}_part{n:0{width}d}.pdf"
        if target.exists() and not overwrite:
            raise PdfToolError(f"{target} already exists (use --force to overwrite)")
        writer = PdfWriter()
        for i in range(start, min(start + every, total)):
            writer.add_page(reader.pages[i])
        _save(writer, target)
        outputs.append(target)
    return outputs


def extract(input_pdf, output, pages: str, overwrite: bool = False,
            password: Optional[str] = None) -> int:
    """Copy selected pages (e.g. '1-3,7') into a new PDF. Returns the page count."""
    output = _check_output(output, [input_pdf], overwrite)
    reader = open_pdf(input_pdf, password)
    indexes = parse_page_ranges(pages, len(reader.pages))
    writer = PdfWriter()
    for i in indexes:
        writer.add_page(reader.pages[i])
    _save(writer, output)
    return len(indexes)


def rotate(input_pdf, output, degrees: int, pages: str = "all", overwrite: bool = False,
           password: Optional[str] = None) -> int:
    """Rotate pages clockwise by 90, 180 or 270 degrees. Returns pages rotated."""
    if degrees % 90 != 0 or degrees % 360 == 0:
        raise PdfToolError("degrees must be 90, 180 or 270")
    output = _check_output(output, [input_pdf], overwrite)
    reader = open_pdf(input_pdf, password)
    targets = set(parse_page_ranges(pages, len(reader.pages)))
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        if i in targets:
            page.rotate(degrees % 360)
        writer.add_page(page)
    _save(writer, output)
    return len(targets)


def info(input_pdf, password: Optional[str] = None) -> Dict[str, object]:
    path = Path(input_pdf)
    reader = open_pdf(path, password)
    meta = reader.metadata
    first = reader.pages[0].mediabox if len(reader.pages) else None
    return {
        "file": path.name,
        "size_kb": round(path.stat().st_size / 1024, 1),
        "pages": len(reader.pages),
        "page_size_points": (round(float(first.width)), round(float(first.height))) if first else None,
        "title": (meta.title if meta else None) or "",
        "author": (meta.author if meta else None) or "",
    }
