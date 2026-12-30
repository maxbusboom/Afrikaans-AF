"""What the app does with files and words, whether it runs as a server or in the browser."""
from __future__ import annotations

import html
import io
from dataclasses import asdict
from pathlib import Path

from afrikaans.analyser import Analyser

# In the browser, the worker that only looks up words does without Pillow, NumPy and pdfium,
# so whatever needs them is imported where it is used.

MAX_PAGES = 1500
MAX_TEXT = 2_000_000
PAGE_CHARS = 3500

SAMPLE = """Die ou visserman het vroegoggend sy visnette in die vissersbootjie gelaai. Sy kleindogter het op die hawemuur gestaan en vir hom gewaai. “Pasop vir die suidoostewind!” het sy geroep, maar hy het net gelag en sy strooihoed opgesit.

Teen skemeraand was die hele dorpsgemeenskap by die vuurtoring. Die vissersvroue het koffie uitgedeel en niemand het ’n woord gesê nie. Toe sien hulle die bootjie se liggie tussen die branders, en die kinders begin hande klap.

Die volgende môre staan die oubaas weer vroeg op. Hy hang sy reënjas oor die stoelleuning en skakel die radio af. “Vandag bly ek by die huis,” sê hy, “en ek skryf ’n brief aan die weerkantoor.”"""


class Problem(Exception):
    """Something to tell the reader, with the HTTP status it amounts to."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def kind_of(name: str, start: bytes) -> str:
    if start.lstrip().startswith(b"%PDF"):
        return "pdf"
    return "text" if name.lower().endswith((".txt", ".md")) else "image"


def title_of(name: str) -> str:
    return Path(name).stem[:200] or "Untitled"


def count_pages(path: Path, kind: str) -> int:
    """Check that a new file can be read at all."""
    from PIL import Image, UnidentifiedImageError

    from .scan import Pdf, ScanError, open_image
    if kind == "pdf":
        try:
            pages = Pdf(path).pages
        except ScanError as e:
            raise Problem(422, str(e)) from e
        if not 0 < pages <= MAX_PAGES:
            raise Problem(422, f"This PDF has {pages} pages; the limit is {MAX_PAGES}.")
        return pages
    try:
        open_image(path)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise Problem(415, "That file isn't a PDF, a picture (JPG, PNG, WebP, TIFF) or a text file.") from e
    return 1


def read_page(analyser: Analyser, path: Path, kind: str, n: int, force_ocr: bool = False,
              turn: int = 0) -> tuple[bytes, str, list[dict], str]:
    """A picture of the page (JPEG), its text, where each word is, and how it was read."""
    from PIL import Image

    from .scan import Pdf, assemble, ocr, open_image, read_pdf_page
    known, mend = analyser.is_word, analyser.repair
    pdf = Pdf(path) if kind == "pdf" else None
    img = pdf.render(n) if pdf else open_image(path)
    if turn:
        img = img.rotate(-turn, expand=True)
    shown, jpeg = img.copy(), io.BytesIO()
    shown.thumbnail((2000, 2000), Image.LANCZOS)
    shown.save(jpeg, "JPEG", quality=82)
    if pdf and not force_ocr:
        lines, origin = read_pdf_page(pdf, n, img, known, mend)
    else:
        lines, origin = ocr(img, known, mend), "ocr"
    text, words = assemble(lines, analyser.join_line_break)
    return jpeg.getvalue(), text, words, origin


def split_text(text: str) -> list[str]:
    """Pasted text has no pages, so cut it at paragraph ends."""
    pages, page = [], ""
    for para in text.replace("\r\n", "\n").split("\n\n"):
        while len(para) > PAGE_CHARS * 2:
            cut = para.rfind(". ", 0, PAGE_CHARS) + 1 or PAGE_CHARS
            pages.append((page + para[:cut]).strip())
            page, para = "", para[cut:].lstrip()
        if page and len(page) + len(para) > PAGE_CHARS:
            pages.append(page.strip())
            page = ""
        page += para + "\n\n"
    return [p for p in [*pages, page.strip()] if p]


def pages_of(text: str) -> list[str]:
    pages = split_text(text)
    if not pages:
        raise Problem(422, "There is no text here to read.")
    return pages


def fix(text: str, words: list[dict], start: int, end: int, was: str, new: str) -> tuple[str, list[dict]]:
    """Correct a misread word in a page's text."""
    if text[start:end] != was:
        raise Problem(409, "The page has changed since you opened it. Reload it and try again.")
    new = " ".join(new.split())
    if not new:
        raise Problem(422, "Type the corrected word.")
    shift = len(new) - (end - start)
    for w in words:
        if w["start"] >= end:
            w["start"] += shift
            w["end"] += shift
        elif w["end"] >= end:
            w["end"] += shift
            w["conf"] = None  # a person has checked it
    return text[:start] + new + text[end:], words


def look_up(analyser: Analyser, q: str, upos: str | None = None) -> dict:
    q = q.strip()
    if not 0 < len(q) <= 100:
        raise Problem(422, "Type one word, up to 100 letters.")
    a = asdict(analyser.lookup(q, upos))
    # Show how a dictionary word is built too, but only from published splits.
    if not a["parts"] and (hit := analyser._annotated(q, q.lower())):
        a["parts"], a["source"] = hit.parts, hit.source
    return a


def anki(vocab: list[dict]) -> str:
    """Anki's own text format: File > Import, no add-on needed."""
    rows = ["#separator:tab", "#html:true", "#deck:Afrikaans", "#columns:Afrikaans\tEnglish\tParts\tSentence"]
    for w in reversed(vocab):
        rows.append("\t".join(" ".join(html.escape(w[k]).split()) for k in ("lemma", "gloss", "breakdown", "sentence")))
    return "\n".join(rows) + "\n"
