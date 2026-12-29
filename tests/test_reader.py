"""The web app end to end: real OCR on drawn pages, real PDFs, real database."""
import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from reader.scan import Line, Word, assemble, mark_paragraphs
from reader.server import SAMPLE, create_app, split_text

FONT = next(p for p in ("/System/Library/Fonts/Supplemental/Georgia.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf")
            if Path(p).exists())  # Pillow's own font has no ô
LINES = ["Die ou visserman het vroegoggend sy visnette in", "die vissersbootjie gelaai. Hy het die hele dorps-",
         "gemeenskap by die vuurtoring gegroet en ’n brief", "vir sy dogter geskryf. Môre staan hy weer vroeg op."]


def drawn(lines=LINES, size=(1500, 700)):
    img = Image.new("RGB", size, "white")
    d, font = ImageDraw.Draw(img), ImageFont.truetype(FONT, 46)
    for i, line in enumerate(lines):
        d.text((90, 80 + i * 90), line, fill="black", font=font)
    return img


def data(img, fmt="PNG"):
    b = io.BytesIO()
    img.save(b, fmt, **({"resolution": 150} if fmt == "PDF" else {}))
    return b.getvalue()


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    with TestClient(create_app(tmp_path_factory.mktemp("var"))) as c:
        yield c


def page(web, doc, n=0):
    for _ in range(300):
        p = web.get(f"/api/documents/{doc}/pages/{n}").json()
        if p["status"] != "waiting":
            return p
        time.sleep(0.1)
    raise AssertionError("still waiting")


def add(web, name, content):
    r = web.post("/api/documents", files={"file": (name, content)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("fmt", ["PNG", "PDF"])
def test_scan(web, fmt):
    p = page(web, add(web, f"bladsy.{fmt.lower()}", data(drawn(), fmt)))
    assert p["status"] == "done" and p["origin"] == "ocr"
    assert "vissersbootjie gelaai" in p["text"] and "dorpsgemeenskap" in p["text"] and "Môre" in p["text"]
    broken = next(w for w in p["words"] if p["text"][w["start"]:w["end"]].startswith("dorps"))
    assert len(broken["boxes"]) == 2 and broken["cut"] == 5
    for w in p["words"]:
        assert all(0 <= v <= 1 for b in w["boxes"] for v in b)
    assert "".join(p["text"][t["start"]:t["end"]] for t in p["tokens"]) == p["text"]
    assert {"opstaan"} == {t["expression"] for t in p["tokens"] if "expression" in t}


def test_sideways_scan_can_be_turned(web):
    doc = add(web, "skeef.png", data(drawn().rotate(90, expand=True)))
    page(web, doc)
    assert web.post(f"/api/documents/{doc}/pages/0/scan?turn=90").status_code == 202
    assert "vissersbootjie" in page(web, doc)["text"]


def test_fix_moves_everything_after_it(web):
    doc = add(web, "fix.png", data(drawn()))
    p = page(web, doc)
    at = p["text"].index("visserman")
    body = {"start": at, "end": at + 9, "was": "visserman", "text": "vis"}
    q = web.post(f"/api/documents/{doc}/pages/0/fix", json=body).json()
    assert q["text"] == p["text"].replace("visserman", "vis", 1)
    assert [q["text"][w["start"]:w["end"]] for w in q["words"]][3:] == [p["text"][w["start"]:w["end"]] for w in p["words"]][3:]
    assert web.post(f"/api/documents/{doc}/pages/0/fix", json=body).status_code == 409


def test_bad_files_are_refused_and_leave_nothing(web):
    before = len(web.get("/api/documents").json())
    assert web.post("/api/documents", files={"file": ("x.pdf", b"%PDF-1.7 broken")}).status_code == 422
    assert web.post("/api/documents", files={"file": ("x.png", b"not a picture")}).status_code == 415
    assert web.post("/api/documents", files={"file": ("x.txt", b"   ")}).status_code == 422
    assert len(web.get("/api/documents").json()) == before


def test_words_and_anki(web):
    w = {"lemma": "hawemuur", "surface": "hawemuur", "gloss": "harbour <wall>", "breakdown": "hawe + muur", "sentence": "’n\tSin."}
    assert web.post("/api/vocab", json=w).status_code == 201
    web.post("/api/vocab", json=w)
    assert len(web.get("/api/vocab").json()) == 1
    row = web.get("/api/vocab/anki").text.splitlines()[-1]
    assert row.split("\t") == ["hawemuur", "harbour &lt;wall&gt;", "hawe + muur", "’n Sin."]


def test_delete(web):
    doc = web.post("/api/sample").json()["id"]
    assert web.delete(f"/api/documents/{doc}").status_code == 204
    assert web.get(f"/api/documents/{doc}/pages/0").status_code == 404


def test_other_sites_cannot_drive_it(web):
    assert web.post("/api/sample", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert web.get("/api/documents", headers={"Host": "evil.example"}).status_code == 403


def test_split_text_loses_nothing():
    text = (SAMPLE + "\n\n") * 12 + "woord " * 4000
    assert "".join("".join(split_text(text)).split()) == "".join(text.split())


def test_paragraphs_and_hyphens():
    line = lambda y, *ws, x=0.1: Line([Word(w, (x + i * .1, y, .09, .02)) for i, w in enumerate(ws)])
    lines = [line(.1, "een", "twee-"), line(.13, "drie"), line(.16, "vier"), line(.25, "vyf")]
    mark_paragraphs(lines)
    text, spans = assemble(lines, lambda a, b: a[:-1] + b)
    assert text == "een tweedrie vier\n\nvyf"
    assert [text[s["start"]:s["end"]] for s in spans] == ["een", "tweedrie", "vier", "vyf"]
