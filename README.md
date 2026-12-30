# Afrikaans reader

A small web app for reading Afrikaans. Add a scan, a photo of a page, a PDF or some text. Every word can be looked up, and long words are taken apart into pieces you can look up too.

**Use it at <https://maxbusboom.github.io/Afrikaans-AF/>.** There is nothing to install and no account.

## Where your files go

The library starts empty. The PDFs you add are saved in your own browser, on your own device, along with your saved words, and they are there when you come back. They are never uploaded: the site is only files, and all the reading happens on your device. This also means that:

- your library doesn't follow you to another browser or device
- clearing the site's data, or using a private window, loses it
- Safari may clear it if you don't visit for a week, unless you add the site to your Home Screen or Dock

The first visit downloads about 10 MB, and the first file you add another 7 MB. The first scan (a page with no text of its own) needs 13 MB more.

## Run it on your own computer

This is only needed for working on the code, or for keeping a library in a folder rather than a browser. You need [uv](https://docs.astral.sh/uv/) and Tesseract (`brew install tesseract`). The Afrikaans OCR model is downloaded for you.

```bash
uv run python -m afrikaans.build   # once: downloads the dictionaries and trains the splitter
uv run python -m reader            # then open http://localhost:7440
```

The build takes about five minutes. Nearly all of that is streaming a 3 GB Wiktionary file, of which it keeps 1 MB.

To read on your phone, run `uv run python -m reader --host 0.0.0.0` and open your computer's IP address on port 7440. There are no accounts, so anyone on the same network can then open your library.

## The website

The site is the same Python, run in the browser by [Pyodide](https://pyodide.org), with Tesseract compiled to WebAssembly. Every push to `main` publishes it to GitHub Pages (`.github/workflows/site.yml`). To build it yourself, after building the dictionaries:

```bash
uv run python -m reader.site --data        # pack the dictionaries into data/site
uv run python -m reader.site               # write the site to dist/
python3 -m http.server -d dist 8000        # then open http://localhost:8000
```

The dictionaries are too large for git, so the workflow takes them from the `data` release. After rebuilding them, run the first command and then:

```bash
gh release upload data data/site/* --clobber && gh workflow run site.yml
```

## How a word is looked up

Dictionaries always go first. Each word stops at the first step that works:

1. **A dictionary headword:** *huis*
2. **A form a dictionary lists:** *briewe*, from *brief*
3. **A regular inflection of a dictionary word:** *visnette*, from *visnet*
4. **A compound split by linguists**, from the AuCoPro dataset: *vissers·bootjie*
5. **A compound split by the app's own splitter:** *lewe·ns·versekering·s·maatskappy*
6. **A prefix or suffix on a known word:** *on·gemaklikheid*
7. **Not translated.** The app says whether the spelling is correct, shows any parts it knows, and suggests likely misreadings.

The panel always shows which dictionary or method an answer came from.

Separable verbs are linked across a sentence, so *staan* in "Hy staan vroeg op" also offers *opstaan*.

## How well it works

Measured on data kept out of training (`uv run python -m afrikaans.evaluate`):

| | |
|---|---|
| Compounds split exactly right, joining letters included | 92.8% of 1,891 |
| Simple words correctly left whole | 92.3% of 413 |
| Part of speech | 94.7% |
| Base form | 98.3% |
| Running words with a translation, or parts to look up | about 95% |

The last figure comes from government text. The other 5% are mostly correct words that no open dictionary translates, such as *ervaar*.

## Where things are

| | |
|---|---|
| `afrikaans/build.py` | Downloads and converts the dictionaries, trains the models |
| `afrikaans/analyser.py` | The steps above, tokens, separable verbs, repair of misread accents |
| `afrikaans/splitter.py` | The compound splitter |
| `afrikaans/morphology.py` | Inflection and derivation rules |
| `reader/scan.py` | OCR, PDF text, and where each word sits on the page |
| `reader/lettering.py` | Finds the words on illustrated pages, such as picture books |
| `reader/core.py` | What the app does with files and words, shared by the website and the server |
| `reader/static/` | The page itself (plain JavaScript, no build step) |
| `reader/web/`, `reader/browser.py` | The website: saving in the browser, and running the Python there |
| `reader/site.py` | Builds the website |
| `reader/server.py`, `reader/library.py` | The version that runs on your own computer |
| `data/`, `var/`, `dist/` | Built dictionaries; your library; the built website. None is in git. |

Run the tests with `uv run pytest`. The website's tests need Chrome and a built `dist/`, and are skipped without them.

## Sources and licences

| Source | Used for | Licence |
|---|---|---|
| English Wiktionary, via [kaikki.org](https://kaikki.org) | Entries, forms, translations | CC BY-SA 4.0 |
| [FreeDict](https://freedict.org) Afrikaans–English | Translations | GPL 2.0 or later |
| [DSFSI multilingual lexicons](https://doi.org/10.25403/UPresearchdata.27002596) | Subject vocabulary | CC BY-SA 4.0 |
| [LibreOffice spelling dictionary](https://github.com/LibreOffice/dictionaries/tree/master/af_ZA) | Checking that words exist | LGPL 2.1 or later |
| [AuCoPro](https://hdl.handle.net/20.500.12185/395) | Annotated compounds | CC BY 3.0 |
| [UD Afrikaans-AfriBooms](https://github.com/UniversalDependencies/UD_Afrikaans-AfriBooms) | Training the part-of-speech tagger | CC BY-SA 4.0 |
| [Tesseract](https://github.com/tesseract-ocr/tessdata_best) Afrikaans model | OCR | Apache 2.0 |

All of these allow redistribution, but not all of them can be combined in one file. The website therefore keeps the dictionaries in separate files by licence and joins them in the visitor's browser. Its [LICENCES.txt](https://maxbusboom.github.io/Afrikaans-AF/LICENCES.txt) says which is which. The `data/dictionary.sqlite` you build for yourself does mix them, so don't publish that file.
