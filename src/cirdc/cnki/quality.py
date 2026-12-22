"""Explicit abstract quality states for bibliography exports and enrichment."""
import re


def is_truncated_abstract(text):
    compact = re.sub(r'\s+', '', text or '')
    return bool(re.search(r'\[截断\]|[（(]略[）)]', compact) or
                (len(compact) >= 300 and re.search(r'(?:\.{3,}|…+)$', compact)))


def classify_abstract_state(text):
    if not text or not text.strip():
        return 'pending'
    return 'preview' if is_truncated_abstract(text) else 'complete'
