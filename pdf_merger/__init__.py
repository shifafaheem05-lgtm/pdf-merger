"""Merge, split, extract and rotate PDF files."""
from .core import (PdfToolError, extract, info, merge, merge_folder,
                   parse_page_ranges, rotate, split)

__all__ = ["PdfToolError", "extract", "info", "merge", "merge_folder",
           "parse_page_ranges", "rotate", "split"]
__version__ = "1.0.0"
