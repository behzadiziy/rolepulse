"""Text normalisation shared by every source adapter."""

import html
import re

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_BREAK_RE = re.compile(r"(?i)<\s*(?:br|/p|/li|/h\d|/div|/ul|/ol)\s*/?>")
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


def clean_multiline(text) -> str:
    """Strip markup and unescape entities while keeping block breaks as newlines."""
    if not text:
        return ""
    text = _BLOCK_BREAK_RE.sub("\n", str(text))
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [_WS_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def join_tags(tags) -> str:
    if isinstance(tags, (list, tuple)):
        return ", ".join(clean(t) for t in tags if t)
    return clean(tags or "")
