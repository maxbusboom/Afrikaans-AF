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
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter, ImageOps

from .lettering import strips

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
    size: float | None = None               # font size, as a fraction of the page height

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


Known = Callable[[str], bool]
Mend = Callable[[str], str]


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


def letters(s: str) -> int:
    return sum(c.isalpha() for c in s)


def bare(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalpha())


def score(lines: list[Line], known: Known) -> float:
    """How much of this reads as Afrikaans: letters in real words, less those in junk."""
    total = 0.0
    for w in (w for ln in lines for w in ln.words):
        n = letters(w.text)
        if n > 1:
            total += n * (1 if w.conf is None else w.conf / 100) if known(w.text) else -n / 2
    return total


def ocr(img: Image.Image, known: Known, mend: Mend = str) -> list[Line]:
    """`known` says whether something is a word; `mend` undoes typical misreadings of one."""
    grey = ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)
    lines = drop_junk(mended(whole_page(grey), mend), known)
    words = [w for ln in lines for w in ln.words if letters(w.text) > 1]
    if len(words) >= 60 and sum(known(w.text) for w in words) >= 0.85 * len(words):
        return lines  # an ordinary page of print, read well
    other = drop_junk(lettering(grey, known, mend), known)
    return max(lines, other, key=lambda x: score(x, known))


def mended(lines: list[Line], mend: Mend) -> list[Line]:
    for w in (w for ln in lines for w in ln.words):
        w.text = mend(w.text)
    return lines


def whole_page(grey: Image.Image) -> list[Line]:
    """Let Tesseract work out the layout: right for ordinary printed pages."""
    lines = read_tsv(engine([grey], 3), *grey.size)
    # Tesseract is best with words about 40 pixels tall. If these are small, enlarge and read again.
    tall = [w.box[3] * grey.height for ln in lines for w in ln.words]
    height = statistics.median(tall) if tall else 20
    if height < 26 and max(grey.size) < MAX_SIDE / 1.5:
        scale = min(3, 40 / max(height, 8), MAX_SIDE / max(grey.size))
        big = grey.resize((round(grey.width * scale), round(grey.height * scale)), Image.LANCZOS)
        lines = read_tsv(engine([big], 3), *big.size) or lines
    return lines


# Ways to try each line: the height of a capital letter, and whether to thicken the strokes.
# No one way suits every typeface; thin school lettering is invisible to Tesseract unthickened.
TRIES = ((32, False), (36, True), (44, True), (64, True))
PAD = 40


def lettering(grey: Image.Image, known: Known, mend: Mend) -> list[Line]:
    """Cut the lines of text out of the artwork first: right for picture books and posters."""
    found = strips(grey)
    if not found:
        return []
    sheets = []
    for st in found:
        for cap, thicken in TRIES:
            k = cap / st.capital
            size = max(1, round(st.image.width * k)), max(1, round(st.image.height * k))
            sheet = Image.new("L", (size[0] + 2 * PAD, size[1] + 2 * PAD), 255)
            line = st.image.resize(size, Image.LANCZOS)
            sheet.paste(line.filter(ImageFilter.MinFilter(3)) if thicken else line, (PAD, PAD))
            sheets.append(sheet)
    tsv = engine(sheets, 7)      # 7 means "this is a single line"
    reads: dict[int, list[Word]] = {}
    for r in tsv_words(tsv):
        n = int(r["page_num"]) - 1
        st, k = found[n // len(TRIES)], TRIES[n % len(TRIES)][0] / found[n // len(TRIES)].capital
        box = ((int(r["left"]) - PAD) / k + st.x, (int(r["top"]) - PAD) / k + st.y, int(r["width"]) / k, int(r["height"]) / k)
        whole = grey.width, grey.height, grey.width, grey.height
        reads.setdefault(n, []).append(Word(
            mend(r["text"].strip()), tuple(min(1.0, max(0.0, v / s)) for v, s in zip(box, whole)), round(float(r["conf"]), 1)))
    lines = []
    for i, st in enumerate(found):
        tries = [Line(reads[n], size=st.capital * 1.4 / grey.height)
                 for n in range(i * len(TRIES), (i + 1) * len(TRIES)) if n in reads]
        # Print reads the same way more than once. A drawing gives a different "word" each time.
        seen = Counter(x for ln in tries for x in {bare(w.text) for w in ln.words if known(w.text)})
        tries = [ln for ln in tries if any(seen[bare(w.text)] > 1 for w in ln.words)]
        if tries:
            lines.append(max(tries, key=lambda ln: (score([ln], known), sum(w.conf for w in ln.words) / len(ln.words))))
    if lines:
        mark_paragraphs(lines)
    return lines


def drop_junk(lines: list[Line], known: Known) -> list[Line]:
    """Drawings come out as stray letters, so on a page with few words a line must earn its place:
    one real word of three letters or more, or two shorter ones, that Tesseract is sure of."""
    def real(w, conf):
        return letters(w.text) > 1 and w.conf >= conf and known(w.text)

    prose = sum(real(w, 60) for ln in lines for w in ln.words) >= 25
    kept, carry = [], False
    for ln in lines:
        carry |= ln.new_paragraph
        n = letters(ln.text)
        if prose:
            keep = any(real(w, 30) for w in ln.words) or statistics.mean(w.conf for w in ln.words) >= 60
        else:
            good = [w for w in ln.words if real(w, 60)]
            whole = any(letters(w.text) >= 5 and w.conf >= 85 for w in ln.words)    # a name, say
            keep = whole or (sum(letters(w.text) for w in good) >= n * 0.4 and (
                any(letters(w.text) > 2 for w in good) or sum(w.conf >= 80 for w in good) > 1))
        if n and keep and not page_number(ln):
            ln.new_paragraph = carry
            kept.append(ln)
            carry = False
    return kept


def png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def tesseract(images: list[Image.Image], psm: int) -> str:
    """Tesseract's TSV output, with the images as pages 1, 2, 3... in one run."""
    exe = shutil.which("tesseract")
    if not exe:
        raise ScanError("Tesseract is not installed. On a Mac: brew install tesseract")
    if not (TESSDATA / "afr.traineddata").exists():
        raise ScanError("The Afrikaans OCR model is missing. Run: uv run python -m afrikaans.build")
    with tempfile.TemporaryDirectory() as tmp:
        source, data = "stdin", None
        if len(images) == 1:
            data = png(images[0])
        else:
            names = [Path(tmp, f"{i}.png") for i in range(len(images))]
            for name, img in zip(names, images):
                name.write_bytes(png(img))
            source = f"{tmp}/list.txt"
            Path(source).write_text("\n".join(map(str, names)))
        done = subprocess.run(
            [exe, source, "stdout", "--tessdata-dir", str(TESSDATA), "-l", "afr", "--psm", str(psm), "--dpi", str(DPI),
             "-c", "tessedit_create_tsv=1",
             "-c", "thresholding_method=2"],  # Sauvola: judges light and dark locally, so shadows do less harm
            input=data, capture_output=True, timeout=300, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    if done.returncode:
        raise ScanError(done.stderr.decode(errors="replace").strip()[-300:] or "Tesseract failed")
    return done.stdout.decode()


engine = tesseract      # browser.py swaps in Tesseract's WebAssembly build


def tsv_words(tsv: str):
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if r["level"] == "5" and (r["text"] or "").strip():
            yield r


def read_tsv(tsv: str, width: int, height: int) -> list[Line]:
    lines, last_line, last_par = [], None, None
    for r in tsv_words(tsv):
        text = r["text"].strip()
        par = r["block_num"], r["par_num"]
        line = (*par, r["line_num"])
        if line != last_line:
            lines.append(Line([], new_paragraph=par != last_par))
            last_line, last_par = line, par
        lines[-1].words.append(Word(
            text, (int(r["left"]) / width, int(r["top"]) / height, int(r["width"]) / width, int(r["height"]) / height),
            round(float(r["conf"]), 1)))
    return lines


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
        """The PDF's own text, however little there is."""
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
                    chars.append((c, *((tp.get_charbox(i), tp.get_charbox(i, loose=True)) if c.strip() else (None, None))))
            finally:
                doc.close()
        w, h = right - left, top - bottom
        lines, word, boxes, row, sizes = [], "", [], [], []

        def end_word():
            nonlocal word, boxes
            if word and boxes:
                x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
                x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
                row.append(Word(word, ((x0 - left) / w, (top - y1) / h, (x1 - x0) / w, (y1 - y0) / h)))
            word, boxes = "", []

        def end_line():
            nonlocal row, sizes
            end_word()
            if row:
                lines.append(Line(row, size=statistics.median(sizes) / h))
            row, sizes = [], []

        for c, box, loose in chars:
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
                sizes.append(loose[3] - loose[1])   # the font's height, whatever the letter
        end_line()
        return lines

    def picture_share(self, n: int) -> float:
        """How much of the page its largest picture covers. A scan is nearly all picture."""
        with _pdf_lock:
            doc = pdfium.PdfDocument(self.path)
            try:
                page = doc[n]
                w, h = page.get_size()
                best = 0.0
                for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
                    x0, y0, x1, y1 = obj.get_bounds() if hasattr(obj, "get_bounds") else obj.get_pos()
                    best = max(best, (min(x1, w) - max(x0, 0)) * (min(y1, h) - max(y0, 0)) / (w * h))
                return best
            finally:
                doc.close()


def read_pdf_page(pdf: Pdf, n: int, img: Image.Image, known: Known,
                  mend: Mend = str) -> tuple[list[Line], str]:
    """The PDF's own text if it is sound, else OCR; if in doubt, whichever reads as Afrikaans."""
    everything = pdf.text_lines(n)
    own = [ln for ln in everything if not page_number(ln)]
    if own:
        mark_paragraphs(own)
    elif everything and pdf.picture_share(n) < 0.8:
        return [], "pdf"       # only a page number: an illustration in a digital book
    words = [w.text for ln in own for w in ln.words if letters(w.text) > 1]
    text = " ".join(words)
    broken = any(c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or ord(c) < 32 for c in text)
    strange = len(words) >= 12 and sum(map(known, words)) < 0.35 * len(words)   # a font with scrambled letters
    stamp = letters(text) < 40 and pdf.picture_share(n) > 0.8                    # a scan with a caption or stamp on it
    if words and not (broken or strange or stamp):
        return own, "pdf"
    seen = ocr(img, known, mend)
    if words and not broken and score(seen, known) <= max(0, score(own, known)) * 1.2:
        return own, "pdf"
    return seen, "ocr"


def page_number(ln: Line) -> bool:
    top = ln.words[0].box[1]
    return len(ln.words) == 1 and ln.text.isdigit() and len(ln.text) < 5 and (top < 0.1 or top > 0.88)


def mark_paragraphs(lines: list[Line]) -> None:
    """Decide which lines carry on from the one above.

    The best evidence is how the line above ends: if the next word would have
    fitted there, somebody ended that line on purpose."""
    left = [ln.words[0].box[0] for ln in lines]
    right = [ln.words[-1].box[0] + ln.words[-1].box[2] for ln in lines]
    base = [statistics.median(w.box[1] + w.box[3] for w in ln.words) for ln in lines]
    size = [ln.size or max(w.box[3] for w in ln.words) * 1.3 for ln in lines]
    n = len(lines)
    lines[0].new_paragraph = True

    def follows(i):
        """Line i sits below line i-1 in the same column and the same size of type."""
        return (0 < base[i] - base[i - 1] < size[i] * 3.2 and size[i] < size[i - 1] * 1.2 and size[i - 1] < size[i] * 1.2
                and left[i] < right[i - 1] and left[i - 1] < right[i])

    start = 0
    while start < n:                                   # one run of such lines at a time
        end = start + 1
        while end < n and follows(end):
            end += 1
        run = range(start, end)
        lines[start].new_paragraph = True
        steps = [base[i] - base[i - 1] for i in run[1:]]
        usual = statistics.median_low(steps) if steps else 0
        edge = max(right[i] for i in run)
        margin = statistics.median_low([left[i] for i in run])
        for i in run[1:]:
            above, first = lines[i - 1], lines[i].words[0]
            hyphen = above.text[-1] in HYPHENS
            space = first.box[3] * 0.25
            ended_early = right[i - 1] + space + first.box[2] < edge - 0.01
            one_word_each = len(above.words) == 1 and len(lines[i].words) == 1
            indented = 0.012 < left[i] - margin < 0.12 and abs(left[i - 1] - margin) < 0.008 \
                and (i + 1 == end or left[i + 1] < left[i] - 0.008)
            lines[i].new_paragraph = not hyphen and (
                base[i] - base[i - 1] > usual * 1.35 or ended_early or one_word_each or indented)
        start = end


HYPHENS = "-‐\u00ad¬"


def assemble(lines: list[Line], join: Callable[[str, str], str]) -> tuple[str, list[dict]]:
    """One text, plus [{start, end, boxes, conf}] saying where each word sits on the page.

    A word hyphenated across lines becomes one word with two boxes.
    """
    text, spans = "", []
    for ln in lines:
        words = list(ln.words)
        if not words:
            continue
        prev = spans[-1] if spans else None
        before = text[prev["start"]:] if prev else ""
        if (prev and not ln.new_paragraph and len(before) > 1 and before[-1] in HYPHENS and before[-2].isalpha()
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
