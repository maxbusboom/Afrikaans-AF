"""Where the dictionaries and data come from, and their licences."""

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
