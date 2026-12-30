"""The web app end to end: real OCR on drawn pages, real PDFs, real database."""
import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from reader.core import SAMPLE, split_text
from reader.scan import Line, Word, assemble, mark_paragraphs, ocr
from reader.server import create_app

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
    lines = [line(.1, "een", "twee-"), line(.13, "drie", "vier"), line(.16, "vyf", "ses"), line(.25, "sewe")]
    mark_paragraphs(lines)
    text, spans = assemble(lines, lambda a, b: a[:-1] + b)
    assert text == "een tweedrie vier vyf ses\n\nsewe"
    assert [text[s["start"]:s["end"]] for s in spans] == ["een", "tweedrie", "vier", "vyf", "ses", "sewe"]


# ---- picture books: a few big words among borders, crop marks and drawings

def text_pdf(pages):
    """A small PDF with real text. Each page is [(x, y, size, text)], in points from the bottom left."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    for i, page_ in enumerate(pages):
        body = "\n".join(f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET" for x, y, size, text in page_)
        objs += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 490 666] /Contents {5 + 2 * i} 0 R "
                 "/Resources << /Font << /F1 3 0 R >> >> >>", f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"]
    out, at = "%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{a:010} 00000 n \n" for a in at)
    return (out + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF").encode("cp1252")


def test_short_pdf_pages_keep_their_own_text(web):
    body = [(140, 530, 20, "Kies dan drie prente en teken dit in"), (140, 502, 20, "jou klaswerkboek en skryf die woord."),
            (370, 420, 40, "bal"), (370, 350, 40, "kat"), (370, 280, 40, "das")]
    doc = add(web, "boek.pdf", text_pdf([[(50, 50, 14, "2"), (170, 320, 60, "My rok.")], [(430, 50, 14, "3")], body]))
    first, second, third = (page(web, doc, n) for n in range(3))
    assert (first["origin"], first["text"]) == ("pdf", "My rok.")
    assert second["status"] == "done" and second["text"] == ""
    assert third["text"] == ("Kies dan drie prente en teken dit in jou klaswerkboek en skryf die woord.\n\n"
                             "bal\n\nkat\n\ndas")


def picture_page(text):
    img = Image.new("RGB", (2042, 2774), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((86, 2570, 1955, 2690), fill="#ee1c25")
    for x in range(86, 1950, 94):
        d.ellipse((x, 2540, x + 94, 2640), fill="#ee1c25")
    for a in ((0, 86, 80, 86), (86, 0, 86, 74), (1955, 0, 1955, 74), (1960, 86, 2042, 86), (0, 2690, 74, 2690)):
        d.line(a, fill="black", width=3)
    d.ellipse((250, 300, 900, 950), fill="#a5dfef", outline="#f05a72", width=30)      # a face
    for x in (430, 650):
        d.ellipse((x, 520, x + 70, 600), fill="white", outline="black", width=6)
    d.arc((430, 600, 720, 820), 20, 160, fill="black", width=9)
    for i in range(14):
        d.line((1200 + i * 40, 2000, 1260 + i * 37, 2300), fill="#7a4a1c", width=7)
    if text:
        d.text((700, 1250), text, fill="#231f20", font=ImageFont.truetype(FONT, 230))
    return img


@pytest.mark.parametrize("text", ["My rok.", "My kat.", "Ek val.", ""])
def test_ocr_sees_big_words_and_not_drawings(web, text):
    af = web.app.state.reader.analyser
    lines = ocr(picture_page(text), af.is_word, af.repair)
    assert " ".join(ln.text for ln in lines) == text
    for w in (w for ln in lines for w in ln.words):
        assert 0.33 < w.box[0] < 0.8 and 0.44 < w.box[1] < 0.56


def test_better_reading_replaces_old_pages_but_not_corrections(tmp_path):
    from reader.library import Library
    lib = Library(tmp_path)
    doc = lib.new_id()
    lib.add(doc, "x", "pdf", "original.pdf", 2)
    lib.save_page(doc, 0, "oud", [], "ocr")
    lib.save_page(doc, 1, "reggemaak", [], "ocr", edited=True)
    lib.db.execute("PRAGMA user_version=1")
    assert Library(tmp_path).waiting() == [(doc, 0)]
