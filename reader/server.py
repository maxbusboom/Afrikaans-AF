"""The web app.   uv run python -m reader"""
from __future__ import annotations

import html
import ipaddress
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from afrikaans.analyser import Analyser
from afrikaans.build import SOURCES

from .library import Library
from .scan import Pdf, ScanError, assemble, ocr, open_image

log = logging.getLogger("reader")
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 200 * 1024 * 1024
MAX_PAGES = 1500
MAX_TEXT = 2_000_000
PAGE_CHARS = 3500

SAMPLE = """Die ou visserman het vroegoggend sy visnette in die vissersbootjie gelaai. Sy kleindogter het op die hawemuur gestaan en vir hom gewaai. “Pasop vir die suidoostewind!” het sy geroep, maar hy het net gelag en sy strooihoed opgesit.

Teen skemeraand was die hele dorpsgemeenskap by die vuurtoring. Die vissersvroue het koffie uitgedeel en niemand het ’n woord gesê nie. Toe sien hulle die bootjie se liggie tussen die branders, en die kinders begin hande klap.

Die volgende môre staan die oubaas weer vroeg op. Hy hang sy reënjas oor die stoelleuning en skakel die radio af. “Vandag bly ek by die huis,” sê hy, “en ek skryf ’n brief aan die weerkantoor.”"""


class Reader:
    """Holds the analyser, the library and the queue of pages being read."""

    def __init__(self, root: Path):
        self.analyser = Analyser()
        self.library = Library(root)
        self.pool = ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2)), "scan")

    def start(self) -> None:
        for doc, n in self.library.waiting():  # pages left over from last time
            self.pool.submit(self.read_page, doc, n)

    def queue(self, doc: str, pages: int) -> None:
        for n in range(pages):
            self.pool.submit(self.read_page, doc, n)

    def read_page(self, doc: str, n: int, force_ocr: bool = False, turn: int = 0) -> None:
        lib = self.library
        try:
            path = lib.file(doc)
            if path is None:
                return  # deleted while it waited
            picture = lib.folder(doc) / f"{n}.jpg"
            lines, origin = [], "ocr"
            if path.suffix == ".pdf":
                pdf = Pdf(path)
                if not force_ocr and (lines := pdf.text_lines(n)):
                    origin = "pdf"
                img = pdf.render(n)
            else:
                img = open_image(path)
            if turn:
                img = img.rotate(-turn, expand=True)
            shown = img.copy()
            shown.thumbnail((2000, 2000), Image.LANCZOS)
            shown.save(picture, quality=82)
            if not lines:
                lines = ocr(img)
                for word in (w for ln in lines for w in ln.words):
                    word.text = self.analyser.repair_accents(word.text)
            text, words = assemble(lines, self.analyser.join_line_break)
            lib.save_page(doc, n, text, words, origin)
        except ScanError as e:
            lib.set_status(doc, n, "failed", str(e))
        except Exception:
            log.exception("page %s of %s", n, doc)
            if lib.folder(doc).exists():
                lib.set_status(doc, n, "failed", "This page could not be read. The server log has the details.")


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


class TextIn(BaseModel):
    title: str = Field("", max_length=200)
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class TitleIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class FixIn(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    was: str
    text: str = Field(min_length=1, max_length=200)


class WordIn(BaseModel):
    lemma: str = Field(min_length=1, max_length=200)
    surface: str = Field(max_length=200)
    gloss: str = Field(max_length=2000)
    breakdown: str = Field("", max_length=1000)
    sentence: str = Field("", max_length=2000)
    document_id: str | None = None
    page: int | None = None


class GlossIn(BaseModel):
    gloss: str = Field(max_length=2000)


def create_app(root: Path) -> FastAPI:
    reader = Reader(root)
    lib = reader.library

    @asynccontextmanager
    async def life(_):
        reader.start()
        yield
        reader.pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="Afrikaans reader", lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.reader = reader
    names = {"localhost", "testserver", *os.environ.get("READER_HOSTS", "").split(",")} - {""}

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        """There are no accounts, so keep other websites from driving this one."""
        host = (request.url.hostname or "").strip("[]")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if host not in names:
                return JSONResponse({"detail": f"Add {host} to READER_HOSTS to use this address."}, 403)
        if request.method not in ("GET", "HEAD") and \
                request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            return JSONResponse({"detail": "Cross-site request refused."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not request.url.path.endswith("/image"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def need_page(doc: str, n: int) -> dict:
        page = lib.page(doc, n)
        if not page:
            raise HTTPException(404, "There is no such page.")
        return page

    # documents ---------------------------------------------------------
    @app.get("/api/documents")
    def documents():
        return lib.documents()

    @app.post("/api/documents", status_code=201)
    def upload(file: UploadFile):
        name = Path(file.filename or "scan").name
        data = file.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "That file is over 200 MB. Split it and add the parts separately.")
        title = Path(name).stem[:200] or "Untitled"
        if data[:1024].lstrip().startswith(b"%PDF"):
            kind, saved = "pdf", "original.pdf"
        elif name.lower().endswith((".txt", ".md")):
            return paste(TextIn(title=title, text=data.decode("utf-8", errors="replace")[:MAX_TEXT] or " "))
        else:
            kind, saved = "image", "original.png"
            try:
                img = open_image(data)
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                raise HTTPException(415, "That file isn't a PDF, a picture (JPG, PNG, WebP, TIFF) or a text file.")
        doc = lib.new_id()
        path = lib.folder(doc) / saved
        try:
            if kind == "pdf":
                path.write_bytes(data)
                pages = Pdf(path).pages
                if not 0 < pages <= MAX_PAGES:
                    raise ScanError(f"This PDF has {pages} pages; the limit is {MAX_PAGES}.")
            else:
                img.save(path, compress_level=1)
                pages = 1
        except ScanError as e:
            lib.delete(doc)
            raise HTTPException(422, str(e))
        lib.add(doc, title, kind, saved, pages)
        reader.queue(doc, pages)
        return lib.document(doc)

    @app.post("/api/texts", status_code=201)
    def paste(body: TextIn):
        pages = split_text(body.text)
        if not pages:
            raise HTTPException(422, "There is no text here to read.")
        doc = lib.new_id()
        lib.add(doc, body.title.strip() or pages[0].split("\n")[0][:60], "text", None, len(pages))
        for n, text in enumerate(pages):
            lib.save_page(doc, n, text, [], "text")
        return lib.document(doc)

    @app.post("/api/sample", status_code=201)
    def sample():
        return paste(TextIn(title="Die visserman", text=SAMPLE))

    @app.patch("/api/documents/{doc}")
    def rename(doc: str, body: TitleIn):
        lib.rename(doc, body.title.strip())
        return lib.document(doc) or _missing()

    @app.delete("/api/documents/{doc}", status_code=204)
    def delete(doc: str):
        if not lib.document(doc):
            _missing()
        lib.delete(doc)

    def _missing():
        raise HTTPException(404, "That document isn't in the library any more.")

    @app.get("/api/documents/{doc}")
    def document(doc: str):
        return lib.document(doc) or _missing()

    # pages -------------------------------------------------------------
    @app.get("/api/documents/{doc}/pages/{n}")
    def page(doc: str, n: int):
        p = need_page(doc, n)
        lib.opened(doc, n)
        p["tokens"] = reader.analyser.analyse_dicts(p["text"])
        p["has_image"] = (lib.folder(doc) / f"{n}.jpg").exists()
        return p

    @app.get("/api/documents/{doc}/pages/{n}/image")
    def image(doc: str, n: int):
        need_page(doc, n)
        path = lib.folder(doc) / f"{n}.jpg"
        if not path.exists():
            raise HTTPException(404, "This page has no picture yet.")
        return FileResponse(path)

    @app.post("/api/documents/{doc}/pages/{n}/scan", status_code=202)
    def rescan(doc: str, n: int, turn: int = 0):
        """Read the page again with OCR, optionally turned clockwise first."""
        need_page(doc, n)
        if lib.file(doc) is None:
            raise HTTPException(422, "Pasted text has no picture to scan.")
        if turn not in (0, 90, 180, 270):
            raise HTTPException(422, "Pages turn in steps of 90 degrees.")
        lib.set_status(doc, n, "waiting")
        reader.pool.submit(reader.read_page, doc, n, True, turn)
        return {"status": "waiting"}

    @app.post("/api/documents/{doc}/pages/{n}/fix")
    def fix(doc: str, n: int, body: FixIn):
        """Correct a misread word in the page's text."""
        p = need_page(doc, n)
        if p["text"][body.start:body.end] != body.was:
            raise HTTPException(409, "The page has changed since you opened it. Reload it and try again.")
        new = " ".join(body.text.split())
        if not new:
            raise HTTPException(422, "Type the corrected word.")
        shift = len(new) - (body.end - body.start)
        for w in p["words"]:
            if w["start"] >= body.end:
                w["start"] += shift
                w["end"] += shift
            elif w["end"] >= body.end:
                w["end"] += shift
                w["conf"] = None  # a person has checked it
        lib.save_page(doc, n, p["text"][:body.start] + new + p["text"][body.end:], p["words"], p["origin"])
        return page(doc, n)

    # words -------------------------------------------------------------
    @app.get("/api/word")
    def word(q: str, upos: str | None = None):
        q = q.strip()
        if not 0 < len(q) <= 100:
            raise HTTPException(422, "Type one word, up to 100 letters.")
        a = asdict(reader.analyser.lookup(q, upos))
        # Show how a dictionary word is built too, but only from published splits.
        if not a["parts"] and (hit := reader.analyser._annotated(q, q.lower())):
            a["parts"], a["source"] = hit.parts, hit.source
        return a

    @app.get("/api/sources")
    def sources():
        return [{"name": k, **{f: v[f] for f in ("title", "licence", "url")}} for k, v in SOURCES.items()]

    # vocabulary ----------------------------------------------------------
    @app.get("/api/vocab")
    def vocab():
        return lib.vocab()

    @app.post("/api/vocab", status_code=201)
    def save(body: WordIn):
        return lib.save_word(body.model_dump())

    @app.patch("/api/vocab/{wid}", status_code=204)
    def edit(wid: int, body: GlossIn):
        lib.edit_word(wid, body.gloss)

    @app.delete("/api/vocab/{wid}", status_code=204)
    def forget(wid: int):
        lib.delete_word(wid)

    @app.get("/api/vocab/anki")
    def anki():
        """Anki's own text format: File > Import, no add-on needed."""
        rows = ["#separator:tab", "#html:true", "#deck:Afrikaans", "#columns:Afrikaans\tEnglish\tParts\tSentence"]
        for w in reversed(lib.vocab()):
            rows.append("\t".join(" ".join(html.escape(w[k]).split()) for k in ("lemma", "gloss", "breakdown", "sentence")))
        return PlainTextResponse("\n".join(rows) + "\n", headers={
            "Content-Disposition": 'attachment; filename="afrikaans-anki.txt"'})

    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
