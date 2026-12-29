"""Turns Afrikaans text into tokens, and words into dictionary entries.

Every word goes down the same ladder and stops at the first rung that holds:

  exact      a dictionary headword                              huis
  form       an inflected form a dictionary lists               geloop > loop
  inflected  a rule reduces it to a word a dictionary has       visnette > visnet
  annotated  a compound a human annotator has already split     staatshoof
  compound   the splitter's own analysis                        hawe + muur
  derived    a prefix or suffix comes off a known word          on- + gemaklik
  listed     spelled correctly, but no dictionary translates it
  partial    only some pieces are known
  unknown

So the splitter only ever speaks when the dictionaries have nothing to say.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from .dictionary import Dictionary
from .morphology import SEPARABLE, derivations, inflections
from .splitter import Splitter
from .tagger import Tagger
from .text import ACCENTS, TOKEN, normalise, strip_accents, strip_marks

DATA = Path(__file__).resolve().parent.parent / "data"
SOURCE_ORDER = ["wiktionary", "freedict", "translations", "dsfsi"]
RESOLVED = {"exact", "form", "inflected"}
CLAUSE_END = {",", ".", ";", ":", "!", "?", ")", "”", "\"", "—", "–"}
CLAUSE_WORDS = {"en", "maar", "want", "of", "dat", "toe", "terwyl", "omdat", "sodat", "as", "wat", "nie"}
# Letters scanners confuse, tried before other one-letter corrections.
OCR_CONFUSIONS = [("rn", "m"), ("m", "rn"), ("vv", "w"), ("cl", "d"), ("li", "h"), ("ii", "n"), ("0", "o"), ("1", "l"),
                  ("l", "i"), ("i", "l"), ("e", "ê"), ("e", "ë"), ("o", "ô"), ("u", "û"), ("c", "e"), ("h", "b"),
                  ("5", "s"), ("f", "t"), ("t", "f"), ("ij", "y"), ("é", "ë"), ("è", "ë"), ("i", "ï")]
ALPHABET = "abcdefghijklmnopqrstuvwxyzêëôûïéü"


@dataclass
class Token:
    start: int
    end: int
    kind: str                       # word | number | punct | space
    lemma: str
    upos: str = "X"
    status: str | None = None       # how a word was resolved: a rung of the ladder
    mwe: int | None = None          # tokens of one separable verb share this number
    expression: str | None = None   # and the verb they make: staan ... op > opstaan


@dataclass
class Analysis:
    surface: str
    kind: str
    lemma: str
    note: str = ""
    entries: list[dict] = field(default_factory=list)
    parts: list[dict] = field(default_factory=list)
    confidence: float | None = None
    source: str | None = None
    suggestions: list[str] = field(default_factory=list)


class Analyser:
    def __init__(self, data: Path = DATA):
        self.dict = Dictionary(data / "dictionary.sqlite", SOURCE_ORDER)
        self.heads = self.dict.column("SELECT DISTINCT key FROM entries")
        self.forms = self.dict.column("SELECT DISTINCT key FROM forms")
        self.listed = self.dict.column("SELECT key FROM wordlist")
        self.glossed = self.heads | self.forms
        self.splitter = Splitter.load(data / "splitter.json", self.glossed, self.listed)
        self.tags: dict[str, set[str]] = defaultdict(set)
        db: sqlite3.Connection = self.dict.db
        for key, upos in db.execute(
                "SELECT key, upos FROM entries UNION SELECT f.key, e.upos FROM forms f JOIN entries e ON e.id=f.entry_id"):
            if upos and upos != "X":
                self.tags[key].add(upos)
        self.tagger = Tagger.load(data / "tagger.json", self.tags)
        self._resolve = lru_cache(20_000)(self._resolve_uncached)

    # ------------------------------------------------------------ words

    def lookup(self, word: str, upos: str | None = None) -> Analysis:
        """Look a word up. The part of speech, if known, picks between readings."""
        return self._resolve(word, upos, True)

    def split(self, word: str) -> Analysis:
        """Split a word whether or not a dictionary has it whole."""
        key = normalise(word)
        return self._annotated(word, key) or self._compound(word, key) or self._derived(word, key, None) \
            or self._leftover(word, key)

    def _resolve_uncached(self, word: str, upos: str | None, deep: bool) -> Analysis:
        key = normalise(word)
        for k in dict.fromkeys([key, strip_accents(key), key.replace("-", "")]):
            if k and (a := self._dictionary(word, k, upos)):
                return a
        if a := self._inflected(word, key, upos):
            return a
        if deep:
            for step in (self._annotated, self._compound_if_sound):
                if a := step(word, key):
                    return a
            if a := self._derived(word, key, upos):
                return a
        return self._leftover(word, key)

    def _dictionary(self, word: str, key: str, upos: str | None) -> Analysis | None:
        if key not in self.glossed:
            return None
        heads = self.dict.headword(key) if key in self.heads else []
        forms = self.dict.form(key) if key in self.forms else []
        seen = {e["id"] for e in heads}
        forms = [e for e in forms if e["id"] not in seen]
        # "mense" may be listed both as a word and as a form of "mens": the reading
        # that fits the sentence comes first, then the better dictionary.
        def order(e):
            fits = 1 if e["upos"] is None else 0 if e["upos"] == upos or not upos else 2
            return (fits, e["headword"] != word.strip(), self.dict.rank.get(e["source"], 9))
        heads.sort(key=order)
        forms.sort(key=order)
        if heads and forms and upos and all(e["upos"] not in (upos, None) for e in heads) \
                and any(e["upos"] == upos for e in forms):
            heads, forms = forms, heads
        entries = heads + forms
        top = entries[0]
        if top.get("matched") is not None:
            return Analysis(word, "form", top["headword"], f"{top['matched']} of {top['headword']}".strip(), entries)
        return Analysis(word, "exact", top["headword"], entries=entries)

    def _inflected(self, word: str, key: str, upos: str | None) -> Analysis | None:
        found = []
        for i, (base, label, pos) in enumerate(inflections(key)):
            if base not in self.heads:
                continue
            can = self.tags.get(base, set())
            misfit = bool(pos and can and pos not in can)
            if misfit and pos != "ADJ":
                continue  # a plural needs a noun, a participle a verb
            found.append((misfit, bool(upos and pos and upos != pos), i, base, label, pos))
        if not found:
            return None
        *_, base, label, pos = min(found)
        a = self._dictionary(base, base, pos)
        return Analysis(word, "inflected", a.lemma, f"{label} of {a.lemma}", a.entries)

    def _piece(self, text: str, role: str = "part") -> dict:
        """One part of a word, as the reader shows it."""
        if role == "link":
            return {"text": text, "role": "link", "gloss": [], "kind": "link", "lemma": text}
        a = self._resolve(text, None, False)
        if a.kind not in RESOLVED and (deeper := self._derived(text, text, None, shallow=True)):
            a = deeper
        glosses = [e["senses"][0]["gloss"] for e in a.entries[:4] if e["senses"]]   # main senses only
        return {"text": text, "role": role, "kind": a.kind, "lemma": a.lemma, "note": a.note,
                "gloss": list(dict.fromkeys(glosses))[:3]}

    def _pieces(self, path: list[str]) -> list[dict]:
        out = []
        for i, x in enumerate(path):
            if i % 2:
                out += [self._piece(x, "link")] if x else []
                continue
            piece = self._piece(x)
            # hondehok+dak: no dictionary has hondehok, but they do have hond and hok
            if not piece["gloss"] and len(x) > 5:
                hit = self.dict.compound(x)
                inner = hit[0] if hit else self.splitter.decode(x)[0][1]
                if len(inner) > 1 and all(self._known(p) == 2 for p in inner[::2]):
                    out += self._pieces(inner)
                    continue
            out.append(piece)
        return out

    def _annotated(self, word: str, key: str) -> Analysis | None:
        hit = self.dict.compound(key)
        if not hit:
            # kinderboeke: the annotators may only have split kinderboek
            for base, label, _ in inflections(key):
                if hit := self.dict.compound(base):
                    path, source = hit
                    return Analysis(word, "annotated", base, f"{label} of {base}", parts=self._pieces(path), source=source)
            return None
        path, source = hit
        return Analysis(word, "annotated", self._lemma(path), parts=self._pieces(path), source=source)

    def _lemma(self, path: list[str]) -> str:
        """A compound inflects at its end: kinder+boeke > kinderboek."""
        last = self._resolve(path[-1], None, False)
        head = last.lemma.lower() if last.kind in ("form", "inflected") else path[-1]
        if last.kind == "exact":   # boeke has an entry of its own, but is still the plural of boek
            head = next((e["headword"].lower() for e in last.entries if (e.get("matched") or "").startswith("plural")), head)
        return "".join(path[:-1]) + head

    def _known(self, part: str) -> int:
        """2 if a dictionary translates it, 1 if it is only a correct spelling."""
        return 2 if self._resolve(part, None, False).kind in RESOLVED else 1 if part in self.listed else 0

    def _compound(self, word: str, key: str) -> Analysis | None:
        if len(key) < 5 or not re.fullmatch(r"[^\W\d_]+(?:[-'][^\W\d_]+)*", key):
            return None
        ranked = [(s, p) for s, p in self.splitter.decode(key, k=6)]
        top_score = ranked[0][0]
        paths = [(s, p) for s, p in ranked if len(p) > 1 and top_score - s < 4.0]
        if len(ranked[0][1]) == 1 or not paths:
            return None
        # Between near-equal analyses, take the one whose parts the dictionaries know.
        score, path = max(paths, key=lambda x: (min(self._known(p) for p in x[1][::2]) > 0, x[0]))
        confidence = self.splitter.confidence(ranked, path)
        return Analysis(word, "compound", self._lemma(path), parts=self._pieces(path), confidence=round(confidence, 2),
                        source="splitter")

    def _compound_if_sound(self, word: str, key: str) -> Analysis | None:
        """Only believe a split if every part is a real word."""
        a = self._compound(word, key)
        if a and all(self._known(p["text"]) or p["kind"] == "derived" for p in a.parts if p["role"] == "part"):
            if key not in self.listed and a.confidence < 0.6:
                a.suggestions = self.suggest(key)
            return a
        return None

    def _derived(self, word: str, key: str, upos: str | None, shallow: bool = False) -> Analysis | None:
        for base, affix, meaning, where in sorted(derivations(key), key=lambda d: -len(d[0])):
            short = len(affix) < 3
            if len(base) < (4 if short else 3) or (short and affix in ("s", "is", "te") and base not in self.heads):
                continue
            a = self._resolve(base, None, False)
            if a.kind not in RESOLVED and not shallow:
                a = self._annotated(base, base) or self._compound_if_sound(base, base) \
                    or (len(base) > 5 and self._derived(base, base, None, shallow=True)) or a   # on+gemaklik+heid
            if a.kind not in RESOLVED | {"annotated", "compound", "derived"}:
                continue
            piece = self._piece(base) if not a.parts else {
                "text": base, "role": "part", "kind": a.kind, "lemma": a.lemma, "note": " + ".join(p["text"].strip("-") for p in a.parts),
                "gloss": [g for p in a.parts for g in p["gloss"][:1]]}
            fix = {"text": affix + "-" if where == "prefix" else "-" + affix, "role": where, "kind": "affix",
                   "lemma": affix, "gloss": [meaning]}
            return Analysis(word, "derived", key, parts=[fix, piece] if where == "prefix" else [piece, fix])
        return None

    def _leftover(self, word: str, key: str) -> Analysis:
        if key in self.listed:
            a = self._compound(word, key)
            base = next((b for b, _, _ in inflections(key) if b in self.listed and len(b) > 3), key) \
                if key.endswith(("e", "s", "ie")) or key.startswith("ge") else key
            return Analysis(word, "listed", base, "A correct spelling, but none of the dictionaries translates it.",
                            parts=a.parts if a else [], confidence=a.confidence if a else None)
        suggestions = self.suggest(key)
        a = self._compound(word, key)
        if a and any(p["gloss"] for p in a.parts if p["role"] == "part" and len(p["text"]) > 2):
            a.kind, a.suggestions = "partial", suggestions
            return a
        return Analysis(word, "unknown", key, suggestions=suggestions)

    def suggest(self, key: str, limit: int = 5) -> list[str]:
        """Real words one misread or mistyped letter away."""
        if not 3 <= len(key) <= 24:
            return []
        out = []
        for a, b in OCR_CONFUSIONS:
            at = key.find(a)
            while at >= 0:
                out.append(key[:at] + b + key[at + len(a):])
                at = key.find(a, at + 1)
        for i in range(len(key) + 1):
            out += [key[:i] + key[i + 1:], key[:i] + key[i + 1:i + 2] + key[i:i + 1] + key[i + 2:]]
            for c in ALPHABET:
                out += [key[:i] + c + key[i + 1:], key[:i] + c + key[i:]]
        return [w for w in dict.fromkeys(out) if w != key and self._real(w)][:limit]

    def repair(self, text: str) -> str:
        """Undo typical scanning mistakes in one word, where the dictionaries leave no doubt."""
        m = re.fullmatch(r"(\W*)([^\W\d_]{3,})([lI1])([\"”’']?)", text)
        if m and not self._real(normalise(m[2] + m[3])) and self._real(normalise(m[2])):
            return f"{m[1]}{m[2]}!{m[4]}"          # neel” > nee!”
        return self.repair_accents(text)

    def repair_accents(self, text: str) -> str:
        """Undo a misread accent (mêre for môre) in one scanned word.

        Only when the word as scanned is not a word, and exactly one change of
        accent makes it one. Anything less certain is left for the reader."""
        def swap(m):
            word = m.group()
            key = normalise(word)
            if len(key) < 3 or self._real(key) or self.lookup(word).kind not in ("unknown", "partial", "compound", "inflected"):
                return word
            for lose_accent in (False, True):   # an accent is misread more often than invented
                fixes = set()
                for i, c in enumerate(key):
                    base = strip_marks(c)
                    options = (base if lose_accent else "".join(ACCENTS.values())) if c != base else \
                        "" if lose_accent else ACCENTS.get(c, "")
                    fixes |= {(i, o) for o in options if o != c and self._real(key[:i] + o + key[i + 1:])}
                if fixes:
                    break
            if len(fixes) != 1:
                return word
            i, o = fixes.pop()
            return word[:i] + (o.upper() if word[i].isupper() else o) + word[i + 1:]
        return re.sub(r"[^\W\d_]+", swap, text)

    def _real(self, key: str) -> bool:
        return key in self.listed or key in self.glossed

    def is_word(self, text: str) -> bool:
        """Is this, punctuation aside, a word the dictionaries can account for?"""
        words = [normalise(m.group()) for m in TOKEN.finditer(text) if m.lastgroup in ("word", "art")]
        return bool(words) and all(
            self._real(w) or (len(w) > 4 and self.lookup(w).kind not in ("unknown", "partial")) for w in words)

    # ------------------------------------------------------------ text

    def join_line_break(self, left: str, right: str) -> str:
        """Rejoin a word hyphenated at a line end, keeping hyphens that belong to it."""
        body = left.rstrip("-‐‑\u00ad")
        whole, hyphened = normalise(body + right), normalise(f"{body}-{right}")
        if hyphened in self.listed or hyphened in self.glossed:
            return f"{body}-{right}"
        if whole in self.listed or whole in self.glossed:
            return body + right
        keep = right[:1].isupper() or body.isupper() or body[-1:].isdigit() or \
            (body[-1:] in "aeiou" and body[-1:] == right[:1])   # see-eend
        return f"{body}-{right}" if keep else body + right

    def analyse(self, text: str) -> list[Token]:
        """Tokens cover the text exactly: every character is in one and only one."""
        tokens = [Token(m.start(), m.end(), "word" if m.lastgroup == "art" else m.lastgroup, m.group())
                  for m in TOKEN.finditer(text)]
        sentence: list[Token] = []
        mwe = 0
        for t in tokens:
            if t.kind != "space":
                sentence.append(t)
            if (t.kind == "punct" and t.lemma in ".!?") or (t.kind == "space" and "\n\n" in t.lemma):
                mwe = self._sentence(text, sentence, mwe)
                sentence = []
        self._sentence(text, sentence, mwe)
        return tokens

    def _sentence(self, text: str, tokens: list[Token], mwe: int) -> int:
        words = [text[t.start:t.end] for t in tokens]
        for i, (t, w, tag) in enumerate(zip(tokens, words, self.tagger.tag(words) if words else [])):
            if t.kind == "punct":
                t.upos = tag if tag in ("PUNCT", "SYM") else "PUNCT"
                continue
            t.upos = "NUM" if t.kind == "number" else "X" if tag in ("PUNCT", "SYM") else tag
            if t.kind != "word":
                continue
            a = self.lookup(w, t.upos)
            t.status = a.kind
            if a.kind == "unknown" and w[:1].isupper() and (i or t.upos == "PROPN"):
                t.upos = "PROPN"
            t.lemma = self.tagger.lemmas.get(f"{normalise(w)}|{t.upos}") or a.lemma
        return self._separable(tokens, words, mwe)

    def _separable(self, tokens: list[Token], words: list[str], mwe: int) -> int:
        """Link 'staan ... op' and 'op te staan' to opstaan, if a dictionary has it."""
        low = [normalise(w) for w in words]
        verb = lambda k: "VERB" in self.tags.get(k, ()) and k in self.heads
        for i, t in enumerate(tokens):
            if low[i] not in SEPARABLE or t.kind != "word" or t.mwe:
                continue
            j = None
            if i + 2 < len(tokens) and low[i + 1] == "te" and verb(low[i] + normalise(tokens[i + 2].lemma)):
                j = i + 2
            elif i + 1 == len(tokens) or low[i + 1] in CLAUSE_END or low[i + 1] in CLAUSE_WORDS:
                for b in range(i - 1, max(-1, i - 13), -1):
                    if low[b] in CLAUSE_END:
                        break
                    if tokens[b].upos in ("VERB", "AUX") and verb(low[i] + normalise(tokens[b].lemma)):
                        j = b
                        break
            if j is not None:
                mwe += 1
                whole = low[i] + normalise(tokens[j].lemma)
                for x in (t, tokens[j]):
                    x.mwe, x.expression = mwe, whole
        return mwe

    def analyse_dicts(self, text: str) -> list[dict]:
        return [{k: v for k, v in asdict(t).items() if v is not None} for t in self.analyse(text)]
