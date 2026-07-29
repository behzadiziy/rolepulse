"""Text normalisation shared by every source adapter."""

import html
import re

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean(text) -> str:
    """Strip markup, unescape entities, collapse whitespace.

    Sources hand us a mix of raw HTML, escaped HTML and plain text; everything
    downstream (scoring, fingerprinting, export) assumes flat text.
    """
    if not text:
        return ""
    text = _TAG_RE.sub(" ", str(text))
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def join_tags(tags) -> str:
    if isinstance(tags, (list, tuple)):
        return ", ".join(clean(t) for t in tags if t)
    return clean(tags or "")
