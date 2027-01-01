"""Compatibility import for the document reader and Qt previews."""
from .documents import preview_kind, document_text

def show(parent,path,cleanup=False):
    from .qt_preview import show as preview
    return preview(parent,path,cleanup)
