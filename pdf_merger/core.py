"""PDF operations built on pypdf.  All page numbers shown to users are 1-based."""
from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from pypdf import PdfReader, PdfWriter
from pypdf.errors import DependencyError, PdfReadError, PdfStreamError


log = logging.getLogger("pdf_merger")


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
        if re.fullmatch(r"[0-9]+", part):
            start = end = int(part)
        elif re.fullmatch(r"[0-9]*\s*-\s*[0-9]*", part) and part != "-":
            a, b = (x.strip() for x in part.split("-"))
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


_RANGE_SUFFIX = re.compile(r"^[0-9,\-\s]+$|^all$", re.I)


def split_spec(arg: str) -> Tuple[Path, Optional[str]]:
    """'report.pdf:1-3' -> (Path('report.pdf'), '1-3').  Windows drive letters are safe."""
    if ":" in arg:
        head, tail = arg.rsplit(":", 1)
        if _RANGE_SUFFIX.match(tail.strip()) and head:
            return Path(head), tail.strip()
    return Path(arg), None


def open_pdf(path, password: Optional[str] = None, writes_output: bool = True) -> PdfReader:
    path = Path(path)
    if not path.is_file():
        raise PdfToolError(f"file not found: {path}")
    if path.suffix.lower() != ".pdf":
        raise PdfToolError(f"not a PDF file: {path}")
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:  # noqa: SIM102 (kept nested: the comments explain each step)
            # Many PDFs are "owner locked" only: they open with an empty user password.
            # Try the given password, or an empty one, before asking the user for it.
            if reader.decrypt(password or "") == 0:
                if not password:
                    raise PdfToolError(f"{path.name} is password protected (a password is required)")
                raise PdfToolError(f"wrong password for {path.name}")
        _ = len(reader.pages)  # force parsing so broken files fail here
        if writes_output and reader.is_encrypted:
            log.warning("%s is encrypted; the output file will NOT be encrypted", path.name)
        return reader
    except PdfToolError:
        raise
    except DependencyError:
        raise PdfToolError(f"{path.name} uses encryption that needs the 'cryptography' package") from None
    except (PdfReadError, PdfStreamError, OSError, ValueError, KeyError, TypeError,
            AttributeError, IndexError, RecursionError) as exc:
        raise PdfToolError(f"cannot read {path.name}: {exc}") from None


def _check_output(output, inputs: Iterable[Path], overwrite: bool) -> Path:
    output = Path(output)
    if output.suffix.lower() != ".pdf":
        raise PdfToolError("output file must end with .pdf")
    for src in inputs:
        if output.resolve() == Path(src).resolve():
            raise PdfToolError("output file would overwrite an input file")
    if output.is_dir():
        raise PdfToolError(f"output path is a directory: {output}")
    if output.exists() and not overwrite:
        raise PdfToolError(f"{output} already exists (use --force to overwrite)")
    return output


def _save(writer: PdfWriter, output: Path) -> None:
    """Write atomically: build a temp file next to the target, then rename it into place.

    A crash or full disk can therefore never leave a half-written PDF at `output`.
    """
    tmp_name = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".pdfmerger-", suffix=".tmp", dir=output.parent)
        with os.fdopen(fd, "wb") as fh:
            writer.write(fh)
        os.replace(tmp_name, output)
        tmp_name = None
    except OSError as exc:
        raise PdfToolError(f"cannot write {output}: {exc.strerror or exc}") from None
    finally:
        if tmp_name:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def _limit(count: int, max_pages: Optional[int]) -> None:
    if max_pages is not None and count > max_pages:
        raise PdfToolError(f"too many pages: {count} (limit is {max_pages})")


# ---------------------------------------------------------------- operations
class MergeInput(NamedTuple):
    """One input of a merge. `title` is the bookmark text (defaults to the file name)."""
    path: Path
    pages: Optional[str] = None
    password: Optional[str] = None
    title: Optional[str] = None


def _as_merge_input(item) -> MergeInput:
    if isinstance(item, MergeInput):
        return item
    if isinstance(item, tuple):
        return MergeInput(Path(item[0]), *item[1:])
    path, spec = split_spec(str(item))
    return MergeInput(path, spec)


def merge(inputs: Sequence, output, bookmarks: bool = True, overwrite: bool = False,
          password: Optional[str] = None, max_pages: Optional[int] = None) -> Dict[str, int]:
    """Merge PDFs in the given order.

    An input may be 'a.pdf:1-3', a (path, pages) tuple, or a MergeInput (which can carry its
    own password and bookmark title; `password` is the fallback for inputs without one).
    """
    if len(inputs) < 2:
        raise PdfToolError("give at least two PDF files to merge")
    parsed = [_as_merge_input(i) for i in inputs]
    output = _check_output(output, [m.path for m in parsed], overwrite)

    writer = PdfWriter()
    for m in parsed:
        reader = open_pdf(m.path, m.password or password)
        indexes = parse_page_ranges(m.pages or "all", len(reader.pages))
        _limit(len(writer.pages) + len(indexes), max_pages)
        first_page = len(writer.pages)
        for i in indexes:
            writer.add_page(reader.pages[i])
        if bookmarks:
            writer.add_outline_item(title=m.title or m.path.stem, page_number=first_page)
    _save(writer, output)
    return {"files": len(parsed), "pages": len(writer.pages)}


def list_folder_pdfs(folder) -> List[Path]:
    """PDF files directly inside `folder` (any letter case of '.pdf'), in natural order."""
    return sorted((p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() == ".pdf"),
                  key=natural_key)


def merge_folder(folder, output, bookmarks: bool = True, overwrite: bool = False,
                 password: Optional[str] = None, max_pages: Optional[int] = None) -> Dict[str, int]:
    folder = Path(folder)
    if not folder.is_dir():
        raise PdfToolError(f"folder not found: {folder}")
    out_resolved = Path(output).resolve()
    files = [p for p in list_folder_pdfs(folder) if p.resolve() != out_resolved]
    if len(files) < 2:
        raise PdfToolError(f"need at least two PDF files in {folder} (found {len(files)})")
    return merge([(f, None) for f in files], output, bookmarks, overwrite, password, max_pages)


def split(input_pdf, out_dir, every: int = 1, overwrite: bool = False,
          password: Optional[str] = None, max_pages: Optional[int] = None) -> List[Path]:
    """Cut a PDF into parts of `every` pages each: name_part01.pdf, name_part02.pdf ...

    All target names are checked first, and a failure part-way removes the parts this call
    created, so you never end up with a half-finished set.
    """
    if every < 1:
        raise PdfToolError("--every must be at least 1")
    reader = open_pdf(input_pdf, password)
    out_dir = Path(out_dir)
    stem = Path(input_pdf).stem
    total = len(reader.pages)
    _limit(total, max_pages)
    width = max(2, len(str(-(-total // every))))

    targets = [out_dir / f"{stem}_part{n:0{width}d}.pdf"
               for n, _ in enumerate(range(0, total, every), start=1)]
    if out_dir.exists() and not out_dir.is_dir():
        raise PdfToolError(f"output path is not a directory: {out_dir}")
    if not overwrite:
        for target in targets:
            if target.exists():
                raise PdfToolError(f"{target} already exists (use --force to overwrite)")

    created: List[Path] = []
    try:
        for target, start in zip(targets, range(0, total, every)):
            writer = PdfWriter()
            for i in range(start, min(start + every, total)):
                writer.add_page(reader.pages[i])
            existed = target.exists()
            _save(writer, target)
            if not existed:
                created.append(target)
    except PdfToolError:
        for f in created:
            with contextlib.suppress(OSError):
                f.unlink()
        raise
    return targets


def extract(input_pdf, output, pages: str, overwrite: bool = False,
            password: Optional[str] = None, max_pages: Optional[int] = None) -> int:
    """Copy selected pages (e.g. '1-3,7') into a new PDF. Returns the page count."""
    output = _check_output(output, [input_pdf], overwrite)
    reader = open_pdf(input_pdf, password)
    indexes = parse_page_ranges(pages, len(reader.pages))
    _limit(len(indexes), max_pages)
    writer = PdfWriter()
    for i in indexes:
        writer.add_page(reader.pages[i])
    _save(writer, output)
    return len(indexes)


def rotate(input_pdf, output, degrees: int, pages: str = "all", overwrite: bool = False,
           password: Optional[str] = None, max_pages: Optional[int] = None) -> int:
    """Rotate pages clockwise by 90, 180 or 270 degrees. Returns pages rotated."""
    if degrees % 90 != 0 or degrees % 360 == 0:
        raise PdfToolError("degrees must be 90, 180 or 270 (a negative value turns counter-clockwise)")
    output = _check_output(output, [input_pdf], overwrite)
    reader = open_pdf(input_pdf, password)
    _limit(len(reader.pages), max_pages)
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
    reader = open_pdf(path, password, writes_output=False)
    try:
        meta = reader.metadata
    except Exception:  # damaged metadata must not make the whole file unreadable
        meta = None
    first = reader.pages[0].mediabox if len(reader.pages) else None
    return {
        "file": path.name,
        "size_kb": round(path.stat().st_size / 1024, 1),
        "pages": len(reader.pages),
        "page_size_points": (round(float(first.width)), round(float(first.height))) if first else None,
        "title": (meta.title if meta else None) or "",
        "author": (meta.author if meta else None) or "",
        "encrypted": bool(reader.is_encrypted),
    }
