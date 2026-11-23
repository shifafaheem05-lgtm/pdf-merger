"""Command-line interface for pdf_merger."""
from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys

from . import __version__, core
from .core import PdfToolError

PASSWORD_ENV = "PDF_MERGER_PASSWORD"  # noqa: S105 (name of a variable, not a secret)


def _password_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--password", help=f"password for encrypted PDFs (visible in shell history; "
                                      f"prefer --ask-password or the {PASSWORD_ENV} variable)")
    p.add_argument("--ask-password", action="store_true", help="prompt for the password without echoing it")


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--force", action="store_true", help="overwrite existing output files")
    p.add_argument("--max-pages", type=int, metavar="N", help="refuse to produce more than N pages")
    _password_options(p)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdf_merger", description="Merge, split, extract and rotate PDFs.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("merge", help="merge PDFs in the order given (file.pdf:1-3 picks pages)")
    p.add_argument("inputs", nargs="+")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--no-bookmarks", action="store_true", help="do not add a bookmark per input file")
    _common(p)

    p = sub.add_parser("merge-folder", help="merge every PDF in a folder (natural filename order)")
    p.add_argument("folder")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--no-bookmarks", action="store_true")
    _common(p)

    p = sub.add_parser("split", help="split a PDF into parts")
    p.add_argument("input")
    p.add_argument("-d", "--out-dir", default="split_output")
    p.add_argument("--every", type=int, default=1, help="pages per part (default 1)")
    _common(p)

    p = sub.add_parser("extract", help="copy selected pages into a new PDF")
    p.add_argument("input")
    p.add_argument("-p", "--pages", required=True, help="e.g. 1-3,7,10-")
    p.add_argument("-o", "--output", required=True)
    _common(p)

    p = sub.add_parser("rotate", help="rotate pages clockwise")
    p.add_argument("input")
    p.add_argument("-r", "--degrees", type=int, required=True, choices=[90, 180, 270])
    p.add_argument("-p", "--pages", default="all")
    p.add_argument("-o", "--output", required=True)
    _common(p)

    p = sub.add_parser("info", help="show page count, size and metadata")
    p.add_argument("input")
    _password_options(p)
    return parser


def _resolve_password(args):
    """--password, else a hidden prompt (--ask-password), else the environment variable."""
    if args.password:
        return args.password
    if args.ask_password:
        return getpass.getpass("PDF password: ")
    return os.environ.get(PASSWORD_ENV) or None


def run(args) -> int:
    password = _resolve_password(args)
    if args.command == "merge":
        r = core.merge(args.inputs, args.output, not args.no_bookmarks, args.force, password, args.max_pages)
        print(f"Merged {r['files']} files ({r['pages']} pages) into {args.output}")
    elif args.command == "merge-folder":
        r = core.merge_folder(args.folder, args.output, not args.no_bookmarks, args.force, password, args.max_pages)
        print(f"Merged {r['files']} files ({r['pages']} pages) into {args.output}")
    elif args.command == "split":
        files = core.split(args.input, args.out_dir, args.every, args.force, password, args.max_pages)
        print(f"Created {len(files)} files in {args.out_dir}")
    elif args.command == "extract":
        n = core.extract(args.input, args.output, args.pages, args.force, password, args.max_pages)
        print(f"Extracted {n} pages into {args.output}")
    elif args.command == "rotate":
        n = core.rotate(args.input, args.output, args.degrees, args.pages, args.force, password, args.max_pages)
        print(f"Rotated {n} pages by {args.degrees} degrees into {args.output}")
    elif args.command == "info":
        for key, value in core.info(args.input, password).items():
            print(f"{key:>17}: {value}")
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.WARNING, format="Warning: %(message)s", stream=sys.stderr)
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except PdfToolError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
