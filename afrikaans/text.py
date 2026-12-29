"""Afrikaans spelling: normalisation and tokenising."""
from __future__ import annotations

import re
import unicodedata

APOS = "'’‘ʼ`´"
_LETTER = r"[^\W\d_]"
_COMB = r"[\u0300-\u036f\u00ad]"

TOKEN = re.compile(
    rf"(?P<space>\s+)"
    # the article 'n, in every shape scanners and typesetters give it
    rf"|(?P<art>(?:[{APOS}]n|ŉ)(?!{_LETTER}))"
    rf"|(?P<number>R?\d+(?:[.,  ]\d+)*(?:st?e|de|[{APOS}]?s)?(?!{_LETTER}))"
    rf"|(?P<word>(?:{_LETTER}|\d)(?:{_LETTER}|\d|{_COMB})*"
    rf"(?:[{APOS}\-‑](?:{_LETTER}|\d)(?:{_LETTER}|\d|{_COMB})*)*)"
    rf"|(?P<punct>.)",
    re.S,
)


def normalise(s: str) -> str:
    s = s.replace("ŉ", "'n").replace("\u00ad", "").replace("‑", "-").replace("‐", "-")
    s = s.replace("ﬁ", "fi").replace("ﬂ", "fl")
    s = re.sub(f"[{APOS}]", "'", unicodedata.normalize("NFC", s))
    return s.strip().lower()


def strip_accents(s: str) -> str:
    """Drop stress marks (dít, móét) but keep the letters spelling needs (ê, ë, ô, û)."""
    d = unicodedata.normalize("NFD", s)
    return unicodedata.normalize("NFC", d.replace("\u0301", "").replace("\u0300", ""))


# The accented vowels Afrikaans spelling uses.
ACCENTS = {"a": "á", "e": "êëé", "i": "îï", "o": "ôöó", "u": "ûü"}


def strip_marks(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))
