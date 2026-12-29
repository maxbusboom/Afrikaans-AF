# Afrikaans reader

A small web app for reading Afrikaans. Add a scan, a photo of a page, a PDF or some text. Every word can be looked up, and long words are taken apart into pieces you can look up too.

It runs on your own computer. Your documents and saved words are not sent anywhere.

## Set up

You need [uv](https://docs.astral.sh/uv/) and Tesseract (`brew install tesseract`). The Afrikaans OCR model is downloaded for you.

```bash
uv run python -m afrikaans.build   # once: downloads the dictionaries and trains the splitter
uv run python -m reader            # then open http://localhost:7440
```

The build takes about five minutes. Nearly all of that is streaming a 3 GB Wiktionary file, of which it keeps 1 MB.

To read on your phone, run `uv run python -m reader --host 0.0.0.0` and open your computer's IP address on port 7440. There are no accounts, so anyone on the same network can then open your library.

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
| `reader/server.py`, `reader/static/` | The web app (plain JavaScript, no build step) |
| `data/`, `var/` | Built dictionaries; your library. Neither is in git. |

Run the tests with `uv run pytest`.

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

All of these allow redistribution, but the built `data/dictionary.sqlite` mixes GPL and CC BY-SA material. Check the terms before you publish that file.
