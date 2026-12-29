"""Download the open dictionaries, convert them to one SQLite file, train the models.

    uv run python -m afrikaans.build            # everything
    uv run python -m afrikaans.build --models   # retrain only

Downloads are cached in data/sources. The English Wiktionary file is large
(about 3 GB), so it is streamed and only the Afrikaans translations are kept.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sqlite3
import subprocess
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .dictionary import INDEXES, SCHEMA
from .splitter import Splitter
from .tagger import Tagger
from .text import normalise

DATA = Path(__file__).resolve().parent.parent / "data"
SRC = DATA / "sources"

# In order of precedence when several dictionaries have a word.
SOURCES = {
    "wiktionary": {
        "title": "English Wiktionary, Afrikaans entries (kaikki.org)", "licence": "CC-BY-SA-4.0",
        "url": "https://kaikki.org/dictionary/Afrikaans/kaikki.org-dictionary-Afrikaans.jsonl"},
    "freedict": {
        "title": "FreeDict Afrikaans–English 0.2.2", "licence": "GPL-2.0-or-later",
        "url": "https://download.freedict.org/dictionaries/afr-eng/0.2.2/freedict-afr-eng-0.2.2.src.tar.xz",
        "sha512": "bd09d1107f79dc0d07e07eef7902e5551411b5f7a635ab8ab10832592902b457"
                  "003bdc9b13896c2e46fb372210ba41ef8de36df87284070dd8f12ab02b09bfe4"},
    "translations": {
        "title": "English Wiktionary, translation tables (kaikki.org)", "licence": "CC-BY-SA-4.0",
        "url": "https://kaikki.org/dictionary/English/kaikki.org-dictionary-English.jsonl"},
    "dsfsi": {
        "title": "South African multilingual lexicons (DSFSI, University of Pretoria)", "licence": "CC-BY-SA-4.0",
        "url": "https://ndownloader.figshare.com/files/49145419"},
    "hunspell": {
        "title": "Afrikaans spelling dictionary (LibreOffice)", "licence": "LGPL-2.1-or-later",
        "url": "https://raw.githubusercontent.com/LibreOffice/dictionaries/master/af_ZA/"},
    "aucopro": {
        "title": "AuCoPro annotated compounds (van Zaanen, van Huyssteen et al. 2014)", "licence": "CC-BY-3.0",
        "url": "https://sourceforge.net/projects/aucopro/files/latest/download"},
    "afribooms": {
        "title": "UD Afrikaans-AfriBooms treebank", "licence": "CC-BY-SA-4.0",
        "url": "https://raw.githubusercontent.com/UniversalDependencies/UD_Afrikaans-AfriBooms/master/"},
    "tesseract": {
        "title": "Tesseract Afrikaans model (tessdata_best)", "licence": "Apache-2.0",
        "url": "https://github.com/tesseract-ocr/tessdata_best/raw/main/afr.traineddata"},
}

POS = {
    "noun": "NOUN", "adj": "ADJ", "name": "PROPN", "verb": "VERB", "adv": "ADV", "num": "NUM", "pron": "PRON",
    "prep": "ADP", "postp": "ADP", "intj": "INTJ", "det": "DET", "article": "DET", "conj": "CCONJ",
    "particle": "PART",
}


def fetch(url: str, name: str, sha512: str | None = None) -> Path:
    path = SRC / name
    if not path.exists():
        print(f"  downloading {name}", flush=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        # curl, because python.org builds of Python on macOS ship without CA certificates
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(tmp), url], check=True)
        tmp.rename(path)
    if sha512 and hashlib.sha512(path.read_bytes()).hexdigest() != sha512:
        raise SystemExit(f"{path} does not match its checksum; delete it and try again")
    return path


def fetch_translations() -> Path:
    path = SRC / "en_translations_af.jsonl"
    if path.exists():
        return path
    print("  streaming English Wiktionary for Afrikaans translations (about 3 GB, kept: 1 MB)", flush=True)
    tmp = path.with_suffix(".part")
    proc = subprocess.Popen(["curl", "-fsSL", SOURCES["translations"]["url"]], stdout=subprocess.PIPE)
    with tmp.open("w") as out:
        for line in proc.stdout:
            if b'"Afrikaans"' not in line or b'"translations"' not in line:
                continue
            d = json.loads(line)
            for holder in [d, *d.get("senses", [])]:
                for t in holder.get("translations", []):
                    if t.get("lang") == "Afrikaans" and t.get("word"):
                        out.write(json.dumps({"af": t["word"], "en": d["word"], "pos": d["pos"],
                                              "sense": t.get("sense", "")}, ensure_ascii=False) + "\n")
    if proc.wait():
        raise SystemExit("the English Wiktionary download failed part-way; run the build again")
    tmp.rename(path)
    return path


# ---------------------------------------------------------------- converters

class Writer:
    def __init__(self, db):
        self.db = db

    def entry(self, headword, upos, source, senses, reading=None) -> int:
        cur = self.db.execute(
            "INSERT INTO entries(headword,key,lemma,reading,upos,source) VALUES(?,?,?,?,?,?)",
            (headword, normalise(headword), headword, reading, upos, source))
        self.db.executemany(
            "INSERT INTO senses VALUES(?,?,?,'en',?,?)",
            [(cur.lastrowid, i, g, r, x) for i, (g, r, x) in enumerate(senses)])
        return cur.lastrowid

    def form(self, entry_id, form, feats):
        self.db.execute("INSERT INTO forms VALUES(?,?,?,?)", (entry_id, form, normalise(form), feats))


SKIP_FORM = {"table-tags", "inflection-template", "class", "romanization"}
REGISTER = {"slang", "vulgar", "archaic", "obsolete", "dated", "colloquial", "formal", "informal", "figuratively",
            "derogatory", "literary", "rare", "regional", "Internet", "offensive", "dialectal", "euphemistic"}


def convert_wiktionary(w: Writer, path: Path, compounds: dict) -> None:
    pointers = []  # "past participle of loop": a form of loop, not a word of its own
    ids = defaultdict(list)
    for line in path.open():
        d = json.loads(line)
        if d["pos"] in ("character", "symbol", "punct"):
            continue
        word, upos = d["word"], POS.get(d["pos"], "X")
        senses = []
        for s in d["senses"]:
            targets = s.get("form_of") or s.get("alt_of")
            gloss = "; ".join(s.get("glosses", [])[-1:])
            if targets:
                pointers += [(word, upos, t["word"], gloss) for t in targets]
                continue
            if not gloss:
                continue
            tags = [t for t in s.get("tags", []) if t in REGISTER]
            ex = next((f"{e['text']} — {e.get('english') or e.get('translation') or ''}".rstrip(" —")
                       for e in s.get("examples", []) if e.get("text") and len(e["text"]) < 160), None)
            senses.append((gloss, ", ".join(tags) or None, ex))
        if senses:
            ipa = next((x["ipa"] for x in d.get("sounds", []) if x.get("ipa")), None)
            eid = w.entry(word, upos, "wiktionary", senses, ipa)
            ids[normalise(word)].append((eid, upos))
            for f in d.get("forms", []):
                tags = [t for t in f.get("tags", []) if t not in ("inflection", "error-unrecognized-form")]
                if SKIP_FORM & set(tags) or f["form"] in ("-", "") or normalise(f["form"]) == normalise(word):
                    continue
                w.form(eid, f["form"], " ".join(tags))
        for t in d.get("etymology_templates", []):
            if t["name"] in ("compound", "com", "com+", "compound+"):
                parts = [t["args"].get(str(i), "") for i in range(2, 6)]
                parts = [normalise(p) for p in parts if p]
                if len(parts) > 1 and all(re.fullmatch(r"-?[^\W\d_]+-?", p) for p in parts):
                    path_ = align(normalise(word), parts)
                    if path_:
                        compounds.setdefault(normalise(word), (path_, "wiktionary"))
    for word, upos, target, gloss in pointers:
        hits = ids.get(normalise(target), [])
        same = [e for e, u in hits if u == upos] or [e for e, _ in hits]
        for eid in same:
            w.form(eid, word, gloss.split(" of ")[0])


def align(word: str, parts: list[str]) -> list[str] | None:
    """Wiktionary lists the parts but not the linkers: recover [part, linker, part...]
    if the parts really do spell the word."""
    out, at = [], 0
    for i, p in enumerate(parts):
        if p.startswith("-") and p.endswith("-"):
            continue
        p = p.strip("-")
        found = word.find(p, at)
        if found < 0 or found - at > 3 or (i == 0 and found):
            return None
        if out:
            out.append(word[at:found])
        out.append(p)
        at = found + len(p)
    return out if at == len(word) and len(out) >= 3 else None


def convert_freedict(w: Writer, path: Path) -> None:
    with tarfile.open(path) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("afr-eng.tei"))
        root = ET.parse(tar.extractfile(member)).getroot()
    ns = "{http://www.tei-c.org/ns/1.0}"
    glosses = defaultdict(list)
    for e in root.iter(f"{ns}entry"):
        word = (e.findtext(f"{ns}form/{ns}orth") or "").replace("‐", "-").strip()
        for q in e.iter(f"{ns}quote"):
            if word and q.text and q.text.strip() not in glosses[word]:
                glosses[word].append(q.text.strip())
    for word, gs in glosses.items():
        w.entry(word, None, "freedict", [(g, None, None) for g in gs])


def convert_translations(w: Writer, path: Path) -> None:
    by = defaultdict(list)
    for line in path.open():
        t = json.loads(line)
        word = re.sub(r"\s+", " ", t["af"]).strip()
        gloss = t["en"] + (f" ({t['sense']})" if t["sense"] and len(t["sense"]) < 90 else "")
        if gloss not in by[word, POS.get(t["pos"], "X")]:
            by[word, POS.get(t["pos"], "X")].append(gloss)
    for (word, upos), gs in by.items():
        w.entry(word, upos, "translations", [(g, None, None) for g in gs])


def convert_dsfsi(w: Writer, path: Path) -> None:
    """Subject glossaries, English first: [{"recession": ["resessie"]}, ...]"""
    by = defaultdict(dict)
    for pair in json.loads(path.read_text())["en-af"]:
        for en, afs in pair.items():
            for af in afs:
                for word in re.split(r"[;,]", af):
                    word, en_ = word.strip(" “”\"."), re.sub(r"\s+", " ", en).strip()
                    if 1 < len(word) < 60 and en_:
                        by[word[:1].lower() + word[1:]].setdefault(en_.lower(), en_ if en_.isupper() else en_.lower())
    for word, gs in by.items():
        w.entry(word, None, "dsfsi", [(g, None, None) for g in gs.values()])


def expand_hunspell(aff: str, dic: str) -> set[str]:
    """Apply the affix file to every stem, with prefix+suffix combinations."""
    rules, cross = defaultdict(list), {}
    for line in aff.splitlines():
        f = line.split("#")[0].split()
        if len(f) == 4 and f[0] in ("PFX", "SFX") and f[3].isdigit():
            cross[f[1]] = f[2] == "Y"
        elif len(f) >= 5 and f[0] in ("PFX", "SFX"):
            strip, add = "" if f[2] == "0" else f[2], "" if f[3] == "0" else f[3]
            cond = f[4]
            # "^" outside brackets anchors this file's single-letter rules
            rules[f[1]].append((f[0], strip, add, re.compile(cond if f[0] == "PFX" else f"(?:{cond})$")))
    words = set()
    for line in dic.splitlines()[1:]:
        stem, _, flags = line.split("\t")[0].strip().partition("/")
        if not stem or stem[0].isdigit():
            continue
        words.add(stem)
        sfx = [(stem, True)]
        for fl in flags:
            for kind, strip, add, cond in rules.get(fl, []):
                if kind == "SFX" and stem.endswith(strip) and cond.search(stem):
                    made = stem[:len(stem) - len(strip)] + add
                    words.add(made)
                    sfx.append((made, cross.get(fl, False)))
        for fl in flags:
            for kind, strip, add, cond in rules.get(fl, []):
                if kind == "PFX":
                    words.update(add + s for s, ok in sfx if ok and cond.match(s))
    return words


def read_aucopro(path: Path) -> list[tuple[str, list[str]]]:
    text = zipfile.ZipFile(path).read("Data.AUCOPRO.Splitting/List.AUCOPRO.AfrikaansSplitting.txt").decode()
    out = {}
    for line in text.splitlines():
        parts = []
        for piece in line.strip().split(" + "):
            stem, *links = piece.split(" _ ")
            parts += [normalise(stem), "".join(normalise(x) for x in links)]
        parts = parts[:-1]
        if len(parts) >= 3 and all(p and " " not in p for p in parts[::2]):
            out.setdefault("".join(parts), parts)
    return sorted(out.items())


def is_test(word: str) -> bool:
    """A fixed tenth of the annotated compounds is never trained on."""
    return hashlib.sha1(word.encode()).digest()[0] < 26


def read_conllu(path: Path):
    sent, text = [], ""
    for line in path.open():
        line = line.rstrip("\n")
        if line.startswith("# text = "):
            text = line[9:]
        elif not line:
            if sent:
                yield text, sent
            sent = []
        elif line[0].isdigit():
            f = line.split("\t")
            if f[0].isdigit():
                sent.append((f[1], f[2], f[3]))


# ---------------------------------------------------------------- steps

def sources() -> dict[str, Path]:
    s = SOURCES
    af = s["afribooms"]["url"] + "af_afribooms-ud-"
    return {
        "wiktionary": fetch(s["wiktionary"]["url"], "wiktionary-af.jsonl"),
        "freedict": fetch(s["freedict"]["url"], "freedict-afr-eng.tar.xz", s["freedict"]["sha512"]),
        "translations": fetch_translations(),
        "dsfsi": fetch(s["dsfsi"]["url"], "dsfsi-lexicon.json"),
        "aff": fetch(s["hunspell"]["url"] + "af_ZA.aff", "af_ZA.aff"),
        "dic": fetch(s["hunspell"]["url"] + "af_ZA.dic", "af_ZA.dic"),
        "aucopro": fetch(s["aucopro"]["url"], "aucopro.zip"),
        **{k: fetch(f"{af}{k}.conllu", f"{k}.conllu") for k in ("train", "dev", "test")},
        "tesseract": fetch(s["tesseract"]["url"], "../tessdata/afr.traineddata"),
    }


def build_dictionary(src: dict[str, Path]) -> None:
    tmp = DATA / "dictionary.part"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    w, compounds = Writer(db), {}
    for word, parts in read_aucopro(src["aucopro"]):
        compounds[word] = (parts, "aucopro")
    convert_wiktionary(w, src["wiktionary"], compounds)
    convert_freedict(w, src["freedict"])
    convert_translations(w, src["translations"])
    convert_dsfsi(w, src["dsfsi"])
    words = expand_hunspell(src["aff"].read_text(), src["dic"].read_text())
    db.executemany("INSERT OR IGNORE INTO wordlist VALUES(?)", ((normalise(x),) for x in words))
    db.executemany("INSERT INTO compounds VALUES(?,?,?)", ((k, "|".join(p), s) for k, (p, s) in compounds.items()))
    db.executescript(INDEXES)
    db.commit()
    for t in ("entries", "forms", "wordlist", "compounds"):
        print(f"  {t}: {db.execute(f'SELECT count(*) FROM {t}').fetchone()[0]:,}")
    db.execute("VACUUM")
    db.close()
    tmp.rename(DATA / "dictionary.sqlite")


def lexicon(db) -> tuple[set[str], set[str]]:
    glossed = {r[0] for r in db.execute("SELECT key FROM entries UNION SELECT key FROM forms")}
    return glossed, {r[0] for r in db.execute("SELECT key FROM wordlist")}


def splitter_data(path: Path):
    """Compounds, plus their simplest parts as examples of words that do not split."""
    gold = read_aucopro(path)
    train = [g for g in gold if not is_test(g[0])]
    test = [g for g in gold if is_test(g[0])]
    known = {w for w, _ in gold}
    def simple(rows):
        return {p for _, parts in rows for p in parts[::2] if len(p) >= 5 and p not in known and "-" not in p}
    whole_test = simple(test) - simple(train)
    return train, test, sorted(simple(train)), sorted(whole_test)


def train_splitter(src: dict[str, Path]) -> None:
    glossed, listed = lexicon(sqlite3.connect(DATA / "dictionary.sqlite"))
    train, _, simple, _ = splitter_data(src["aucopro"])
    first, last = Counter(), Counter()
    for _, parts in train:
        first.update(parts[:-1:2])
        last[parts[-1]] += 1
    print(f"splitter: {len(train):,} compounds, {len(simple):,} simple words", flush=True)
    s = Splitter(glossed, listed, first=dict(first), last=dict(last))
    s.train(train + [(w, [w]) for w in simple], 6, random.Random(7))
    s.save(DATA / "splitter.json")


def train_tagger(src: dict[str, Path]) -> None:
    db = sqlite3.connect(DATA / "dictionary.sqlite")
    tags = defaultdict(set)
    for key, upos in db.execute("SELECT key, upos FROM entries UNION "
                                "SELECT f.key, e.upos FROM forms f JOIN entries e ON e.id=f.entry_id"):
        if upos and upos != "X":
            tags[key].add(upos)
    sents = [s for _, s in read_conllu(src["train"])]
    print(f"tagger: {len(sents):,} sentences", flush=True)
    t = Tagger(tags)
    t.train([[(form, upos) for form, _, upos in s] for s in sents], 8, random.Random(7))
    lemmas = defaultdict(Counter)
    for s in sents:
        for form, lemma, upos in s:
            lemmas[f"{normalise(form)}|{upos}"][lemma] += 1
    t.save(DATA / "tagger.json", {k: c.most_common(1)[0][0] for k, c in lemmas.items()})


def train_models(src: dict[str, Path]) -> None:
    with ProcessPoolExecutor(2) as pool:
        for job in [pool.submit(train_splitter, src), pool.submit(train_tagger, src)]:
            job.result()


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--models", action="store_true", help="retrain without rebuilding the dictionary")
    args = a.parse_args()
    src = sources()
    if not args.models:
        print("dictionary")
        build_dictionary(src)
    train_models(src)


if __name__ == "__main__":
    main()
