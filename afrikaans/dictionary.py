"""One SQLite file for every dictionary. build.py writes it; the app only reads it."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE entries(
  id INTEGER PRIMARY KEY, headword TEXT NOT NULL, key TEXT NOT NULL,
  lemma TEXT NOT NULL, reading TEXT, upos TEXT, frequency_rank INTEGER,
  source TEXT NOT NULL);
CREATE TABLE senses(
  entry_id INTEGER NOT NULL REFERENCES entries(id), ord INTEGER NOT NULL,
  gloss TEXT NOT NULL, gloss_lang TEXT NOT NULL, register TEXT, example TEXT);
CREATE TABLE forms(
  entry_id INTEGER NOT NULL REFERENCES entries(id), form TEXT NOT NULL,
  key TEXT NOT NULL, feats TEXT);
-- Correct spellings, with no translation.
CREATE TABLE wordlist(key TEXT PRIMARY KEY) WITHOUT ROWID;
-- Splits published by a source rather than computed. parts: "a|s|b"
CREATE TABLE compounds(key TEXT PRIMARY KEY, parts TEXT NOT NULL, source TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX entries_key ON entries(key);
CREATE INDEX senses_entry ON senses(entry_id, ord);
CREATE INDEX forms_key ON forms(key);
CREATE INDEX forms_entry ON forms(entry_id);
"""


class Dictionary:
    def __init__(self, path: Path, source_order: list[str]):
        if not path.exists():
            raise FileNotFoundError(f"{path} is missing; run `uv run python -m afrikaans.build` first")
        self.path = path
        self.rank = {s: i for i, s in enumerate(source_order)}
        self._local = threading.local()

    @property
    def db(self) -> sqlite3.Connection:
        # SQLite connections are per thread; requests and the OCR worker differ.
        if not hasattr(self._local, "db"):
            self._local.db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            self._local.db.row_factory = sqlite3.Row
        return self._local.db

    def _entries(self, rows) -> list[dict]:
        out = []
        for r in rows:
            e = dict(r)
            e["senses"] = [dict(s) for s in self.db.execute(
                "SELECT gloss, gloss_lang, register, example FROM senses WHERE entry_id=? ORDER BY ord", (e["id"],))]
            e["forms"] = [dict(f) for f in self.db.execute(
                "SELECT DISTINCT form, feats FROM forms WHERE entry_id=? LIMIT 12", (e["id"],))]
            out.append(e)
        out.sort(key=lambda e: (self.rank.get(e["source"], 99), e["id"]))
        return out

    def headword(self, key: str) -> list[dict]:
        return self._entries(self.db.execute("SELECT * FROM entries WHERE key=?", (key,)).fetchall())

    def form(self, key: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT e.*, f.feats AS matched FROM forms f JOIN entries e ON e.id=f.entry_id "
            "WHERE f.key=? GROUP BY e.id", (key,)).fetchall()
        return self._entries(rows)

    def compound(self, key: str) -> tuple[list[str], str] | None:
        r = self.db.execute("SELECT parts, source FROM compounds WHERE key=?", (key,)).fetchone()
        return (r["parts"].split("|"), r["source"]) if r else None

    def column(self, sql: str) -> set[str]:
        return {r[0] for r in self.db.execute(sql)}
