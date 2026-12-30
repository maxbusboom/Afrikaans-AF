"""The web app.   uv run python -m reader"""
from __future__ import annotations

import ipaddress
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from afrikaans.analyser import Analyser
from afrikaans.sources import SOURCES

from . import core
from .core import MAX_TEXT, Problem
from .library import Library
from .scan import ScanError

log = logging.getLogger("reader")
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 200 * 1024 * 1024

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
            jpeg, text, words, origin = core.read_page(
                self.analyser, path, "pdf" if path.suffix == ".pdf" else "image", n, force_ocr, turn)
            (lib.folder(doc) / f"{n}.jpg").write_bytes(jpeg)
            lib.save_page(doc, n, text, words, origin)
        except ScanError as e:
            lib.set_status(doc, n, "failed", str(e))
        except Exception:
            log.exception("page %s of %s", n, doc)
            if lib.folder(doc).exists():
                lib.set_status(doc, n, "failed", "This page could not be read. The server log has the details.")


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

    @app.exception_handler(Problem)
    async def problem(_, e: Problem):
        return JSONResponse({"detail": str(e)}, e.status)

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
        title, kind = core.title_of(name), core.kind_of(name, data[:1024])
        if kind == "text":
            return paste(TextIn(title=title, text=data.decode("utf-8", errors="replace")[:MAX_TEXT] or " "))
        saved = "original.pdf" if kind == "pdf" else "original"
        doc = lib.new_id()
        path = lib.folder(doc) / saved
        path.write_bytes(data)
        try:
            pages = core.count_pages(path, kind)
        except Problem:
            lib.delete(doc)
            raise
        lib.add(doc, title, kind, saved, pages)
        reader.queue(doc, pages)
        return lib.document(doc)

    @app.post("/api/texts", status_code=201)
    def paste(body: TextIn):
        pages = core.pages_of(body.text)
        doc = lib.new_id()
        lib.add(doc, body.title.strip() or pages[0].split("\n")[0][:60], "text", None, len(pages))
        for n, text in enumerate(pages):
            lib.save_page(doc, n, text, [], "text")
        return lib.document(doc)

    @app.post("/api/sample", status_code=201)
    def sample():
        return paste(TextIn(title="Die visserman", text=core.SAMPLE))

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
        text, words = core.fix(p["text"], p["words"], body.start, body.end, body.was, body.text)
        lib.save_page(doc, n, text, words, p["origin"], edited=True)
        return page(doc, n)

    # words -------------------------------------------------------------
    @app.get("/api/word")
    def word(q: str, upos: str | None = None):
        return core.look_up(reader.analyser, q, upos)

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
        return PlainTextResponse(core.anki(lib.vocab()))

    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
