"""The website in a real browser: files are added, read, kept and deleted with no server behind it.

Needs Chrome, and dist/ from `uv run python -m reader.site`. SITE_URL tests a published copy instead.
"""
import functools
import http.server
import os
import threading
from pathlib import Path

import pytest
from test_reader import data, drawn, text_pdf

DIST = Path(__file__).resolve().parent.parent / "dist"
LIVE = os.environ.get("SITE_URL")
sync_api = pytest.importorskip("playwright.sync_api")
if not LIVE and not (DIST / "index.html").exists():
    pytest.skip("dist/ is not built", allow_module_level=True)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128            # the page asks for many files at once


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def translate_path(self, path):     # GitHub serves the site from a folder, not from the top
        return super().translate_path(path.removeprefix("/Afrikaans-AF"))


@pytest.fixture(scope="module")
def site():
    if LIVE:
        yield LIVE
        return
    server = Server(("127.0.0.1", 0), functools.partial(Quiet, directory=DIST))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/Afrikaans-AF/"
    server.shutdown()


@pytest.fixture
def page(site, tmp_path):
    with sync_api.sync_playwright() as p:
        browser = getattr(p, os.environ.get("BROWSER", "chromium"))
        channel = {} if "BROWSER" in os.environ else {"channel": "chrome"}
        ctx = browser.launch_persistent_context(str(tmp_path / "profile"), **channel)
        page = ctx.new_page()
        page.set_default_timeout(30_000)
        page.problems, page.outside, page.sent = [], [], []
        page.on("pageerror", lambda e: page.problems.append(f"{e} {e.stack}"))
        page.on("console", lambda m: m.type == "error" and page.problems.append(m.text))
        ctx.on("request", lambda r: (not r.url.startswith((site, "blob:", "data:")) and page.outside.append(r.url),
                                     r.method != "GET" and page.sent.append(r.url)))
        page.goto(site)
        yield page
        assert (page.problems, page.outside, page.sent) == ([], [], [])     # and nothing left the browser
        ctx.close()


def until(page, js):
    """Playwright's own wait_for_function needs eval, which the site forbids."""
    for _ in range(300):
        if page.evaluate(js):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"never true: {js}\n{page.locator('body').inner_text()[-500:]}")


def add(page, *files):
    page.locator("input[type=file]").first.set_input_files(
        [{"name": n, "mimeType": "application/octet-stream", "buffer": b} for n, b in files])


def test_a_new_visitor_has_an_empty_library_and_their_pdf_is_kept(page, site):
    page.wait_for_selector(".drop")
    assert page.locator(".docs li").count() == 0
    add(page, ("My boek.pdf", text_pdf([[(170, 320, 60, "My rok.")], [(170, 320, 60, "My bal.")]])))
    page.wait_for_selector(".scan .w >> nth=1")
    assert page.locator(".tools h1").inner_text() == "My boek"
    page.get_by_label("Next page").click()
    until(page, "document.querySelector('.pager')?.innerText.includes('2 of 2') && document.querySelectorAll('.scan .w').length === 2")
    until(page, "document.querySelector('.scan img').naturalWidth > 500")
    page.locator(".scan .w").nth(1).click()
    page.wait_for_selector("#panel .entry")
    assert page.locator("#panel .word").inner_text() == "bal"
    page.get_by_role("button", name="Save bal").click()
    page.get_by_role("button", name="Saved").wait_for()

    page.goto("about:blank")            # come back later
    page.goto(site)
    page.wait_for_selector(".docs li")
    assert "My boek" in page.locator(".docs li").inner_text() and "2 pages" in page.locator(".docs li").inner_text()
    until(page, "document.querySelector('img.thumb').naturalWidth > 0")
    page.get_by_role("link", name="My words").click()
    assert page.locator(".vocab b").inner_text() == "bal"
    with page.expect_download() as got:
        page.get_by_role("button", name="Export for Anki").click()
    assert Path(got.value.path()).read_text().splitlines()[-1].startswith("bal\t")

    page.get_by_role("link", name="Library").click()
    page.on("dialog", lambda d: d.accept())
    page.get_by_label("Delete My boek").click()
    until(page, "!document.querySelector('.docs')")
    assert page.evaluate("""async () => {
        const db = await new Promise(r => { const o = indexedDB.open('afrikaans-reader'); o.onsuccess = () => r(o.result); });
        const n = {};
        for (const s of ['documents', 'files', 'pages', 'images'])
            n[s] = await new Promise(r => { const q = db.transaction(s).objectStore(s).count(); q.onsuccess = () => r(q.result); });
        return n; }""") == {"documents": 0, "files": 0, "pages": 0, "images": 0}


def test_scans_are_read_and_corrected(page):
    page.wait_for_selector(".drop")
    add(page, ("skandering.pdf", data(drawn(), "PDF")))
    page.wait_for_selector(".scan .w >> nth=20")
    page.get_by_role("button", name="Text", exact=True).click()
    text = page.locator(".text").inner_text()
    assert "vissersbootjie gelaai" in text and "dorpsgemeenskap" in text and "Môre" in text
    page.get_by_text("visserman", exact=True).click()
    page.get_by_text("Correct this word").click()
    page.get_by_label("Corrected word").fill("vis")
    page.get_by_role("button", name="Correct", exact=True).click()
    until(page, "document.querySelector('.text').innerText.startsWith('Die ou vis het')")
    page.reload()
    until(page, "document.querySelector('.text')?.innerText.startsWith('Die ou vis het')")
    page.get_by_label("Scan this page again").select_option("0")
    until(page, "document.querySelector('.text')?.innerText.startsWith('Die ou visserman')")


def test_words_text_and_bad_files(page):
    page.wait_for_selector(".drop")
    page.locator("#q").fill("lewensversekeringsmaatskappy")
    page.locator("#q").press("Enter")
    page.wait_for_selector("#panel .split")
    assert "maatskappy" in page.locator("#panel .split").inner_text()
    add(page, ("stukkend.pdf", b"%PDF-1.7 broken"))
    page.get_by_text("could not be opened").wait_for()
    add(page, ("x.png", b"not a picture"))
    page.get_by_text("isn't a PDF, a picture").wait_for()
    assert page.locator(".docs li").count() == 0
    page.get_by_role("button", name="Try a sample").click()
    page.wait_for_selector(".text .w >> nth=50")
