"""Build the website: the whole reader as files that any static host can serve.

    uv run python -m reader.site --data    # after building the dictionaries: pack them into data/site
    uv run python -m reader.site           # write the site to dist/

GitHub runs the second on every push, with data/site taken from the repository's "data" release.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import re
import shutil
import sqlite3
import subprocess
import tarfile
import zipfile
from pathlib import Path

from afrikaans.dictionary import INDEXES, SCHEMA
from afrikaans.sources import SOURCES

ROOT = Path(__file__).resolve().parent.parent
DATA, DIST, CACHE = ROOT / "data", ROOT / "dist", ROOT / "data" / "vendor"
PACKED = DATA / "site"

PYODIDE = "314.0.8"
WHEEL = "pypdfium2-5.16.1-py3-none-pyemscripten_2026_0_wasm32.whl"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full/"
# url: (sha256, files to take from it; None for the file itself)
VENDOR = {
    f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz": (
        "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb",
        ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]),
    "https://registry.npmjs.org/tesseract.js-core/-/tesseract.js-core-6.1.2.tgz": (
        "1b5863e7d912de9fc639222a38ede7876b2344565f8ad8d9527b242b0d793e24",
        ["tesseract-core-simd-lstm.js", "tesseract-core-simd-lstm.wasm"]),
    CDN + "numpy-2.4.6-cp314-cp314-pyemscripten_2026_0_wasm32.whl": (
        "a292c1f5d7d8a2208cd5e94fc467604c131cabcd2fc14fed6eefde121e7fabdf", None),
    CDN + "pillow-12.2.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl": (
        "e29838b7a756e4ee0f27a9cfa9a387ee0dfa2e9dd44be2dd595130b9f9d93ac3", None),
    "https://files.pythonhosted.org/packages/7d/20/0311a18007bf108e23c35ebe4701c580183bc3a870111be162bf917117cd/" + WHEEL: (
        "6ab3e96d6b0607ac50c10a02a28bdd1ed40480fc94c14077aa08b1a6300597aa", None),
}
CODE = ["afrikaans/__init__.py", "afrikaans/analyser.py", "afrikaans/dictionary.py", "afrikaans/morphology.py",
        "afrikaans/sources.py", "afrikaans/splitter.py", "afrikaans/tagger.py", "afrikaans/text.py",
        "reader/__init__.py", "reader/browser.py", "reader/core.py", "reader/lettering.py", "reader/scan.py"]
MODELS = ["splitter.json", "tagger.json"]
CSP = "default-src 'self'; img-src 'self' blob:; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; form-action 'none'; base-uri 'none'"


def pack_data() -> None:
    """The dictionaries have licences that can't all be combined in one file, so each kind gets its own."""
    shutil.rmtree(PACKED, ignore_errors=True)
    PACKED.mkdir(parents=True)
    of = "entry_id IN (SELECT id FROM src.entries WHERE {})"
    gpl, cc = "source='freedict'", "source<>'freedict'"
    for name, take in {
        "cc": {"entries": cc, "senses": of.format(cc), "forms": of.format(cc), "compounds": "1"},
        "gpl": {"entries": gpl, "senses": of.format(gpl), "forms": of.format(gpl)},
        "lgpl": {"wordlist": "1"},
    }.items():
        path = PACKED / f"dictionary-{name}.sqlite"
        db = sqlite3.connect(path)
        db.executescript(SCHEMA)
        db.execute("ATTACH ? AS src", (str(DATA / "dictionary.sqlite"),))
        for table in ("entries", "senses", "forms", "wordlist", "compounds", "meta"):
            if table in take:
                db.execute(f"INSERT INTO {table} SELECT * FROM src.{table} WHERE {take[table]}")
            elif name != "cc":              # the cc file is the one the others are added to
                db.execute(f"DROP TABLE {table}")
        if name == "cc":
            db.executescript(INDEXES)
        db.commit()
        db.execute("DETACH src")
        db.execute("VACUUM")
        db.close()
    for f in [*(DATA / m for m in MODELS), DATA / "tessdata" / "afr.traineddata"]:
        shutil.copy(f, PACKED)
    with tarfile.open(DATA / "sources" / "freedict-afr-eng.tar.xz") as tar:
        gpl_text = tar.extractfile("afr-eng/COPYING").read()
    for f in list(PACKED.iterdir()):
        Path(f"{f}.gz").write_bytes(gzip.compress(f.read_bytes(), 9, mtime=0))
        f.unlink()
        print(f"  {f.name}.gz  {Path(f'{f}.gz').stat().st_size / 1e6:.1f} MB")
    (PACKED / "GPL-2.0.txt").write_bytes(gpl_text)
    (PACKED / "LGPL-2.1.txt").write_bytes(fetch(
        "https://www.gnu.org/licenses/old-licenses/lgpl-2.1.txt", "20e50fe7aae3e56378ebf0417d9de904f55a0e61e4df315333e632a4d3555d95"))


def fetch(url: str, sha256: str) -> bytes:
    path = CACHE / url.rsplit("/", 1)[1]
    if not path.exists():
        print("  downloading", path.name, flush=True)
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", str(tmp), url], check=True)
        tmp.rename(path)
    data = path.read_bytes()
    if (got := hashlib.sha256(data).hexdigest()) != sha256:
        raise SystemExit(f"{path} does not match its checksum (it is {got}); delete it and try again")
    return data


def swap(text: str, old: str, new: str) -> str:
    if old not in text:
        raise SystemExit(f"expected to find {old!r}")
    return text.replace(old, new)


def notices() -> str:
    out = ["Afrikaans reader: sources and licences", "",
           "Each dictionary file in data/ holds material under one kind of licence:", "",
           "dictionary-cc.sqlite    Wiktionary and DSFSI (CC BY-SA 4.0), AuCoPro (CC BY 3.0)",
           "dictionary-gpl.sqlite   FreeDict (GPL 2.0 or later)",
           "dictionary-lgpl.sqlite  LibreOffice spelling dictionary (LGPL 2.1 or later)",
           "splitter.json           trained on AuCoPro (CC BY 3.0)",
           "tagger.json             trained on UD AfriBooms (CC BY-SA 4.0)", "",
           "They were converted to SQLite from the sources below by afrikaans/build.py and reader/site.py in",
           "https://github.com/maxbusboom/Afrikaans-AF", ""]
    for s in SOURCES.values():
        out += [s["title"], f"  {s['licence']}", f"  {s['url']}", ""]
    out += ["Software in vendor/", "",
            "Pyodide, MPL 2.0, https://github.com/pyodide/pyodide",
            "Tesseract.js-core, Apache 2.0, https://github.com/naptha/tesseract.js-core",
            "pypdfium2, Apache 2.0 or BSD 3-clause, https://github.com/pypdfium2-team/pypdfium2",
            "NumPy, BSD 3-clause, https://numpy.org", "Pillow, MIT-CMU, https://python-pillow.org", "",
            "Licence texts", "",
            "https://creativecommons.org/licenses/by-sa/4.0/", "https://creativecommons.org/licenses/by/3.0/",
            "data/GPL-2.0.txt", "data/LGPL-2.1.txt", "https://www.apache.org/licenses/LICENSE-2.0"]
    return "\n".join(out) + "\n"


def build() -> None:
    if not PACKED.exists():
        raise SystemExit("data/site is missing; run `uv run python -m reader.site --data` first")
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.copytree(ROOT / "reader" / "static", DIST)
    shutil.copytree(ROOT / "reader" / "web", DIST, dirs_exist_ok=True)     # its backend.js replaces the server's
    shutil.copytree(PACKED, DIST / "data")
    (DIST / "vendor").mkdir()
    for url, (sha256, members) in VENDOR.items():
        data = fetch(url, sha256)
        if members is None:
            (DIST / "vendor" / url.rsplit("/", 1)[1]).write_bytes(data)
            continue
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for m in members:
                (DIST / "vendor" / m).write_bytes(tar.extractfile(f"package/{m}").read())
    with zipfile.ZipFile(DIST / "python.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name in CODE:
            z.writestr(zipfile.ZipInfo(name), (ROOT / name).read_bytes(), zipfile.ZIP_DEFLATED)
    (DIST / "LICENCES.txt").write_text(notices())

    def edit(name, *swaps):
        text = (DIST / name).read_text()
        for old, new in swaps:
            text = swap(text, old, new)
        (DIST / name).write_text(text)

    # Pyodide needs a worker that is a module, and modules can only load other modules.
    core = DIST / "vendor" / "tesseract-core-simd-lstm.js"
    core.with_suffix(".mjs").write_text(core.read_text() + "\nexport default TesseractCore;\n")
    core.unlink()

    edit("worker.js", ("PDFIUM_WHEEL", WHEEL))
    # Every address carries the version, so a browser never mixes files from two of them.
    version = hashlib.sha256()
    for f in sorted(p for p in DIST.rglob("*") if p.is_file() and p.parent.name != "vendor"):
        version.update(f.read_bytes())
    v = "?v=" + version.hexdigest()[:10]
    edit("app.js", ("'./backend.js'", f"'./backend.js{v}'"))
    edit("index.html", ('src="app.js"', f'src="app.js{v}"'), ('href="style.css"', f'href="style.css{v}"'),
         ('<meta charset="utf-8">', f'<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">'))
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"dist/ is ready: {size / 1e6:.0f} MB")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--data", action="store_true", help="pack the built dictionaries for publishing")
    pack_data() if a.parse_args().data else build()
