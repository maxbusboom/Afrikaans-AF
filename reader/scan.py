"""Pages in, words with positions out: Tesseract for pictures, pdfium for PDFs.

Both routes produce the same thing, a list of Lines, which `assemble` turns into
one running text plus the box or boxes each stretch of that text came from.
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import statistics
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

TESSDATA = Path(__file__).resolve().parent.parent / "data" / "tessdata"
DPI = 300
MAX_SIDE = 5000
_pdf_lock = threading.Lock()  # pdfium is not thread-safe


@dataclass
class Word:
    text: str
    box: tuple[float, float, float, float]  # x, y, width, height as fractions of the page
    conf: float | None = None               # 0 to 100, only from OCR


@dataclass
class Line:
    words: list[Word]
    new_paragraph: bool = False


class ScanError(RuntimeError):
    pass


def open_image(data: bytes | Path) -> Image.Image:
    img = Image.open(io.BytesIO(data) if isinstance(data, bytes) else data)
    img = ImageOps.exif_transpose(img)  # phones store photos sideways with a note to turn them
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        paper = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(paper, img)
    img = img.convert("RGB")
    if max(img.size) > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    return img


def ocr(img: Image.Image) -> list[Line]:
    exe = shutil.which("tesseract")
    if not exe:
        raise ScanError("Tesseract is not installed. On a Mac: brew install tesseract")
    if not (TESSDATA / "afr.traineddata").exists():
        raise ScanError("The Afrikaans OCR model is missing. Run: uv run python -m afrikaans.build")
    grey = ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)
    lines = tesseract(exe, grey)
    # Tesseract is best with words about 40 pixels tall. If these are small, enlarge and read again.
    tall = [w.box[3] * grey.height for ln in lines for w in ln.words]
    height = statistics.median(tall) if tall else 20
    if height < 26 and max(grey.size) < MAX_SIDE / 1.5:
        scale = min(3, 40 / max(height, 8), MAX_SIDE / max(grey.size))
        lines = tesseract(exe, grey.resize((round(grey.width * scale), round(grey.height * scale)), Image.LANCZOS)) or lines
    return lines


def tesseract(exe: str, grey: Image.Image) -> list[Line]:
    buf = io.BytesIO()
    grey.save(buf, "PNG", compress_level=1)
    done = subprocess.run(
        [exe, "stdin", "stdout", "--tessdata-dir", str(TESSDATA), "-l", "afr", "--psm", "3", "--dpi", str(DPI),
         "-c", "tessedit_create_tsv=1",
         "-c", "thresholding_method=2"],  # Sauvola: judges light and dark locally, so shadows do less harm
        input=buf.getvalue(), capture_output=True, timeout=300,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    if done.returncode:
        raise ScanError(done.stderr.decode(errors="replace").strip()[-300:] or "Tesseract failed")
    return read_tsv(done.stdout.decode(), *grey.size)


def read_tsv(tsv: str, width: int, height: int) -> list[Line]:
    lines, last_line, last_par = [], None, None
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (r["text"] or "").strip()
        if r["level"] != "5" or not text:
            continue
        par = r["block_num"], r["par_num"]
        line = (*par, r["line_num"])
        if line != last_line:
            lines.append(Line([], new_paragraph=par != last_par))
            last_line, last_par = line, par
        lines[-1].words.append(Word(
            text, (int(r["left"]) / width, int(r["top"]) / height, int(r["width"]) / width, int(r["height"]) / height),
            round(float(r["conf"]), 1)))
    # Specks and rules on the page come out as short, low-confidence "words".
    kept, carry = [], False
    for ln in lines:
        carry |= ln.new_paragraph
        good = [w for w in ln.words if any(c.isalnum() for c in w.text)]
        if good and statistics.mean(w.conf for w in good) >= 25:
            kept.append(Line(ln.words, carry))
            carry = False
    return kept


class Pdf:
    def __init__(self, path: Path):
        self.path = path
        try:
            with _pdf_lock:
                doc = pdfium.PdfDocument(path)
                self.pages = len(doc)
                doc.close()
        except pdfium.PdfiumError as e:
            raise ScanError("This PDF could not be opened. It may be damaged or password-protected.") from e

    def render(self, n: int, dpi: int = DPI) -> Image.Image:
        with _pdf_lock:
            doc = pdfium.PdfDocument(self.path)
            try:
                page = doc[n]
                scale = min(dpi / 72, MAX_SIDE / max(page.get_size()))
                return page.render(scale=scale).to_pil().convert("RGB")
            finally:
                doc.close()

    def text_lines(self, n: int) -> list[Line]:
        """The PDF's own text, or nothing if the page is just a picture."""
        with _pdf_lock:
            doc = pdfium.PdfDocument(self.path)
            try:
                page = doc[n]
                if page.get_rotation():
                    return []  # boxes would need turning too; OCR handles these pages
                left, bottom, right, top = page.get_mediabox()
                crop = page.get_cropbox()
                left, bottom, right, top = crop or (left, bottom, right, top)
                tp = page.get_textpage()
                count = tp.count_chars()
                chars = []
                for i in range(count):
                    c = tp.get_text_range(i, 1)
                    chars.append((c, tp.get_charbox(i) if c.strip() else None))
            finally:
                doc.close()
        w, h = right - left, top - bottom
        lines, word, boxes, row = [], "", [], []

        def end_word():
            nonlocal word, boxes
            if word and boxes:
                x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
                x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
                row.append(Word(word, ((x0 - left) / w, (top - y1) / h, (x1 - x0) / w, (y1 - y0) / h)))
            word, boxes = "", []

        def end_line():
            nonlocal row
            end_word()
            if row:
                lines.append(Line(row))
            row = []

        for c, box in chars:
            if c in ("\r", "\n"):
                end_line()
            elif c in ("\x02", "\ufffe"):     # how pdfium reports a hyphen that breaks a word across lines
                word += "-"
                end_line()
            elif not c.strip() or box is None:
                end_word()
            else:
                word += c
                boxes.append(box)
        end_line()
        letters = sum(ch.isalpha() for ln in lines for wd in ln.words for ch in wd.text)
        total = sum(len(wd.text) for ln in lines for wd in ln.words)
        if letters < 20 or letters / total < 0.5:
            return []
        mark_paragraphs(lines)
        return lines


def mark_paragraphs(lines: list[Line]) -> None:
    """A wider gap, a first-line indent, or a change of column starts a paragraph."""
    lines[0].new_paragraph = True
    tops = [min(w.box[1] for w in ln.words) for ln in lines]
    lefts = [ln.words[0].box[0] for ln in lines]
    heights = [max(w.box[3] for w in ln.words) for ln in lines]
    steps = [b - a for a, b in zip(tops, tops[1:]) if 0 < b - a < 0.1]
    usual = statistics.median(steps) if steps else 0.02
    for i in range(1, len(lines)):
        gap = tops[i] - tops[i - 1]
        indent = lefts[i] - lefts[i - 1]
        next_back = i + 1 == len(lines) or lefts[i + 1] < lefts[i] - 0.008
        lines[i].new_paragraph = (
            gap > usual * 1.45 or gap < -usual or (0.012 < indent < 0.1 and next_back)
            or heights[i] > heights[i - 1] * 1.4 or heights[i - 1] > heights[i] * 1.4)


def assemble(lines: list[Line], join: Callable[[str, str], str]) -> tuple[str, list[dict]]:
    """One text, plus [{start, end, boxes, conf}] saying where each word sits on the page.

    A word hyphenated across lines becomes one word with two boxes.
    """
    text, spans = "", []
    hyphens = "-‐\u00ad¬"
    for ln in lines:
        words = list(ln.words)
        if not words:
            continue
        prev = spans[-1] if spans else None
        before = text[prev["start"]:] if prev else ""
        if (prev and not ln.new_paragraph and len(before) > 1 and before[-1] in hyphens and before[-2].isalpha()
                and words[0].text[0].isalpha()):
            w = words.pop(0)
            joined = join(before[:-1] + "-", w.text)
            text = text[:prev["start"]] + joined
            prev["end"] = len(text)
            prev["boxes"].append(list(w.box))
            prev["cut"] = len(joined) - len(w.text)  # where in the word the line broke
            if w.conf is not None:
                prev["conf"] = min(prev["conf"] or 100, w.conf)
        elif text:
            text += "\n\n" if ln.new_paragraph else " "
        for w in words:
            if text and not text[-1].isspace():
                text += " "
            spans.append({"start": len(text), "end": len(text) + len(w.text), "boxes": [list(w.box)], "conf": w.conf})
            text += w.text
    return text, spans
