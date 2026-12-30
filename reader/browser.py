"""The reader's Python inside a web page (Pyodide). worker.js calls these; everything passes as JSON."""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

from afrikaans.analyser import Analyser
from afrikaans.sources import SOURCES

DATA = Path(__file__).resolve().parent.parent / "data"
FILE, PICTURE = Path("/file"), Path("/page.jpg")
log = logging.getLogger("reader")
analyser: Analyser


class NeedsOcr(Exception):
    """Tesseract is a large download, so it is only fetched for the first page that needs it."""


def join_dictionaries() -> None:
    """The dictionaries are published apart, one file for each licence. Put them back together."""
    db = sqlite3.connect(DATA / "dictionary-cc.sqlite")
    db.execute("PRAGMA synchronous=OFF")
    db.execute("PRAGMA journal_mode=OFF")
    for name in ("gpl", "lgpl"):
        path = DATA / f"dictionary-{name}.sqlite"
        db.execute("ATTACH ? AS other", (str(path),))
        for (table,) in db.execute("SELECT name FROM other.sqlite_master WHERE type='table'").fetchall():
            db.execute(f"INSERT INTO main.{table} SELECT * FROM other.{table}")
        db.commit()
        db.execute("DETACH other")
        path.unlink()
    db.close()
    (DATA / "dictionary-cc.sqlite").rename(DATA / "dictionary.sqlite")


def start(recognise) -> None:
    global analyser
    if not (DATA / "dictionary.sqlite").exists():
        join_dictionaries()
    analyser = Analyser(DATA)
    if recognise:
        from . import scan
        scan.engine = lambda images, psm: tesseract(recognise, images, psm)


HEADER = "level page_num block_num par_num line_num word_num left top width height conf text".replace(" ", "\t")


def tesseract(recognise, images, psm: int) -> str:
    from .scan import png
    rows = [HEADER]
    for i, img in enumerate(images):
        tsv = recognise(png(img), psm)
        if tsv is None:
            raise NeedsOcr
        for row in tsv.splitlines():
            level, _, rest = row.split("\t", 2)
            rows.append(f"{level}\t{i + 1}\t{rest}")
    return "\n".join(rows)


def open_file(name: str) -> str:
    from .core import MAX_TEXT, Problem, count_pages, kind_of, pages_of, title_of
    try:
        with FILE.open("rb") as f:
            kind = kind_of(name, f.read(1024))
        pages = pages_of(FILE.read_text("utf-8", errors="replace")[:MAX_TEXT]) if kind == "text" else count_pages(FILE, kind)
    except Problem as e:
        return json.dumps({"problem": str(e)})
    return json.dumps({"title": title_of(name), "kind": kind, "pages": pages})


def read(kind: str, n: int, force: bool, turn: int) -> str:
    from .core import read_page
    from .scan import ScanError
    try:
        jpeg, text, words, origin = read_page(analyser, FILE, kind, n, force, turn)
    except NeedsOcr:
        return json.dumps({"needs_ocr": True})
    except ScanError as e:
        return json.dumps({"error": str(e)})
    except MemoryError:
        raise
    except Exception:
        log.exception("page %s", n)
        return json.dumps({"error": "This page could not be read."})
    PICTURE.write_bytes(jpeg)
    return json.dumps({"text": text, "words": words, "origin": origin})


def call(name: str, args: str) -> str:
    from . import core
    try:
        return json.dumps(JOBS[name](core, *json.loads(args)))
    except core.Problem as e:
        return json.dumps({"problem": str(e)})


def _fix(core, *args):
    text, words = core.fix(*args)
    return {"text": text, "words": words}


JOBS = {
    "analyse": lambda core, text: analyser.analyse_dicts(text),
    "word": lambda core, q, upos: core.look_up(analyser, q, upos),
    "paste": lambda core, text: core.pages_of(text[:core.MAX_TEXT]),
    "sample": lambda core: {"title": "Die visserman", "pages": core.pages_of(core.SAMPLE)},
    "fix": _fix,
    "anki": lambda core, vocab: core.anki(vocab),
    "sources": lambda core: [{"name": k, **{f: v[f] for f in ("title", "licence", "url")}} for k, v in SOURCES.items()],
}
