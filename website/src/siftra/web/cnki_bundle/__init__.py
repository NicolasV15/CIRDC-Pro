"""Explicit, local CNKI reading-bundle construction; never run by reader GETs."""

from .extractor import extract_thesis_enrich_patch
from .inspector import inspect_bytes, inspect_file

__all__ = ["extract_thesis_enrich_patch", "inspect_bytes", "inspect_file"]
