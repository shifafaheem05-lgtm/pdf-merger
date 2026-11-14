"""Merge, split, extract and rotate PDF files."""
from .core import (MergeInput, PdfToolError, extract, info, list_folder_pdfs, merge,
                   merge_folder, parse_page_ranges, rotate, split)

__all__ = ["MergeInput", "PdfToolError", "extract", "info", "list_folder_pdfs", "merge",
           "merge_folder", "parse_page_ranges", "rotate", "split"]
__version__ = "2.0.0"
