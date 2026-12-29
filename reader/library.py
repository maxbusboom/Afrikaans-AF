"""The reader's own data: documents, pages and saved words, in one SQLite file."""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, file TEXT,
  created TEXT NOT NULL DEFAULT (datetime('now')), last_page INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS pages(
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE, n INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting',   -- waiting | done | failed
  origin TEXT, error TEXT, text TEXT NOT NULL DEFAULT '', words TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY(document_id, n));
CREATE TABLE IF NOT EXISTS vocab(
  id INTEGER PRIMARY KEY, lemma TEXT NOT NULL UNIQUE, surface TEXT NOT NULL, gloss TEXT NOT NULL,
  breakdown TEXT NOT NULL DEFAULT '', sentence TEXT NOT NULL DEFAULT '', document_id TEXT, page INTEGER,
  created TEXT NOT NULL DEFAULT (datetime('now')));
"""


# Raise this when pages would be read better than before: they are then read again,
# except pages with corrections made by hand.
READER_VERSION = 2


class Library:
    def __init__(self, root: Path):
        self.root = root
        self.files = root / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.db.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
        if "edited" not in {r["name"] for r in self.db.execute("PRAGMA table_info(pages)")}:
            self.db.execute("ALTER TABLE pages ADD COLUMN edited INTEGER NOT NULL DEFAULT 0")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < READER_VERSION:
            self.db.execute("UPDATE pages SET status='waiting' WHERE origin IN ('ocr','pdf') AND NOT edited")
            self.db.execute(f"PRAGMA user_version={READER_VERSION}")

    @property
    def db(self) -> sqlite3.Connection:
        if not hasattr(self._local, "db"):
            db = sqlite3.connect(self.root / "library.sqlite", timeout=20, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            self._local.db = db
        return self._local.db

    def folder(self, doc: str) -> Path:
        return self.files / doc

    # documents
    def new_id(self) -> str:
        doc = uuid.uuid4().hex[:12]
        self.folder(doc).mkdir()
        return doc

    def add(self, doc: str, title: str, kind: str, file: str | None, pages: int) -> None:
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO documents(id,title,kind,file) VALUES(?,?,?,?)", (doc, title, kind, file))
        self.db.executemany("INSERT INTO pages(document_id,n) VALUES(?,?)", [(doc, n) for n in range(pages)])
        self.db.execute("COMMIT")

    def documents(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT d.id, d.title, d.kind, d.created, d.last_page, count(p.n) pages, "
            "sum(p.status='waiting') waiting, sum(p.status='failed') failed, "
            "substr((SELECT text FROM pages WHERE document_id=d.id AND n=0),1,160) opening "
            "FROM documents d LEFT JOIN pages p ON p.document_id=d.id GROUP BY d.id ORDER BY d.created DESC, d.rowid DESC")]

    def document(self, doc: str) -> dict | None:
        return next((d for d in self.documents() if d["id"] == doc), None)

    def file(self, doc: str) -> Path | None:
        r = self.db.execute("SELECT file FROM documents WHERE id=?", (doc,)).fetchone()
        return self.folder(doc) / r["file"] if r and r["file"] else None

    def rename(self, doc: str, title: str) -> None:
        self.db.execute("UPDATE documents SET title=? WHERE id=?", (title, doc))

    def opened(self, doc: str, n: int) -> None:
        self.db.execute("UPDATE documents SET last_page=? WHERE id=?", (n, doc))

    def delete(self, doc: str) -> None:
        self.db.execute("DELETE FROM documents WHERE id=?", (doc,))
        shutil.rmtree(self.folder(doc), ignore_errors=True)

    # pages
    def page(self, doc: str, n: int) -> dict | None:
        r = self.db.execute("SELECT * FROM pages WHERE document_id=? AND n=?", (doc, n)).fetchone()
        return {**dict(r), "words": json.loads(r["words"])} if r else None

    def save_page(self, doc: str, n: int, text: str, words: list[dict], origin: str, edited: bool = False) -> None:
        self.db.execute("UPDATE pages SET status='done', error=NULL, text=?, words=?, origin=?, edited=? "
                        "WHERE document_id=? AND n=?",
                        (text, json.dumps(words, ensure_ascii=False), origin, edited, doc, n))

    def set_status(self, doc: str, n: int, status: str, error: str | None = None) -> None:
        self.db.execute("UPDATE pages SET status=?, error=? WHERE document_id=? AND n=?", (status, error, doc, n))

    def waiting(self) -> list[tuple[str, int]]:
        return [tuple(r) for r in self.db.execute("SELECT document_id, n FROM pages WHERE status='waiting' ORDER BY rowid")]

    # vocabulary
    def vocab(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT v.*, d.title document FROM vocab v LEFT JOIN documents d ON d.id=v.document_id ORDER BY v.id DESC")]

    def save_word(self, w: dict) -> dict:
        self.db.execute(
            "INSERT INTO vocab(lemma,surface,gloss,breakdown,sentence,document_id,page) "
            "VALUES(:lemma,:surface,:gloss,:breakdown,:sentence,:document_id,:page) "
            "ON CONFLICT(lemma) DO UPDATE SET surface=excluded.surface, gloss=excluded.gloss, "
            "breakdown=excluded.breakdown, sentence=excluded.sentence, document_id=excluded.document_id, page=excluded.page", w)
        return dict(self.db.execute("SELECT * FROM vocab WHERE lemma=?", (w["lemma"],)).fetchone())

    def edit_word(self, wid: int, gloss: str) -> None:
        self.db.execute("UPDATE vocab SET gloss=? WHERE id=?", (gloss, wid))

    def delete_word(self, wid: int) -> None:
        self.db.execute("DELETE FROM vocab WHERE id=?", (wid,))
