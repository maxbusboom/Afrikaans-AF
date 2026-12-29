"""Hard cases for the analyser. Strict on where a word is cut, relaxed about glosses."""
import random

import pytest

from afrikaans.analyser import Analyser
from afrikaans.build import SRC, align, is_test, read_aucopro
from afrikaans.splitter import Splitter


@pytest.fixture(scope="module")
def af():
    return Analyser()


def cut(a):
    return "+".join(p["text"] for p in a.parts)


@pytest.mark.parametrize("word,kind,lemma", [
    ("huis", "exact", "huis"), ("vuurtoring", "exact", "vuurtoring"), ("briewe", "form", "brief"),
    ("oë", "form", "oog"), ("geëet", "form", "eet"), ("visnette", "inflected", "visnet"),
    ("verkeersligte", "inflected", "verkeerslig"), ("opgesit", "inflected", "opsit"), ("’n", "exact", "'n"),
    ("foto’s", "form", "foto"),
])
def test_dictionaries_come_first(af, word, kind, lemma):
    a = af.lookup(word)
    assert (a.kind, a.lemma) == (kind, lemma)
    assert a.entries


@pytest.mark.parametrize("word,parts", [
    ("hawemuur", "hawe+muur"), ("dorpsgemeenskap", "dorp+s+gemeenskap"), ("perdewa", "perd+e+wa"),
    ("arbeidsongeskiktheidsversekering", "arbeid+s+ongeskiktheid+s+versekering"),
    ("lewensversekeringsmaatskappy", "lewe+ns+versekering+s+maatskappy"),
    ("onafhanklikheidsverklaring", "onafhanklikheid+s+verklaring"), ("see-eend", "see+-+eend"),
    ("hondehokdak", "hond+e+hok+dak"), ("skoolhoofvergadering", "skool+hoof+vergadering"),
])
def test_compounds(af, word, parts):
    assert cut(af.lookup(word)) == parts


def test_compound_lemma_drops_only_the_last_inflection(af):
    assert af.lookup("kinderboeke").lemma == "kinderboek"


def test_derivation_keeps_the_longest_known_base(af):
    assert cut(af.lookup("ongemaklikheid")) == "on-+gemaklikheid"


@pytest.mark.parametrize("misread,right", [("vvoord", "woord"), ("skoalhoof", "skoolhoof")])
def test_misreadings_get_suggestions(af, misread, right):
    a = af.lookup(misread)
    assert a.kind in ("unknown", "partial") and right in a.suggestions


def test_nonsense_is_not_split(af):
    assert af.lookup("xqzt").kind == "unknown"


def test_separable_verbs(af):
    pairs = lambda s: {t.expression for t in af.analyse(s) if t.expression}
    assert pairs("Hy staan elke oggend vroeg op.") == {"opstaan"}
    assert pairs("Hy probeer om op te staan.") == {"opstaan"}
    assert pairs("Die boek lê op die tafel.") == set()


def test_tokens_cover_any_text_exactly(af):
    rng = random.Random(3)
    texts = ["", "'n", "R1 200,50 op 3de Mei; foto’s—en ma's!", "ŉ Hond", "a\u0301b 中文 😀 \x00", "-- 'n-n '"]
    alphabet = "abeêë'’-–.,!  \n0159Rnŉ中\u0301\u00ad"
    texts += ["".join(rng.choice(alphabet) for _ in range(60)) for _ in range(300)]
    for text in texts:
        at = 0
        for t in af.analyse(text):
            assert t.start == at and t.end > at, text
            at = t.end
        assert at == len(text), text


def test_line_breaks(af):
    assert af.join_line_break("slaap-", "kamer") == "slaapkamer"
    assert af.join_line_break("Suid-", "Afrika") == "Suid-Afrika"
    assert af.join_line_break("see-", "eend") == "see-eend"


def test_split_is_lossless(af):
    for word, _ in read_aucopro(SRC / "aucopro.zip")[::40]:
        for _, path in af.splitter.decode(word, k=3):
            assert "".join(path) == word


def test_held_out_accuracy(af):
    gold = [g for g in read_aucopro(SRC / "aucopro.zip") if is_test(g[0])]
    right = sum((a := af._compound(w, w)) is not None and
                [p["text"] for p in a.parts] == [x for x in parts if x] for w, parts in gold)
    assert right / len(gold) > 0.92


def test_empty_model_still_decodes():
    assert Splitter(set(), set()).decode("huiswerk")


def test_align_recovers_linkers():
    assert align("staatshoof", ["staat", "hoof"]) == ["staat", "s", "hoof"]
    assert align("bome", ["boom", "e"]) is None


def test_misread_accents(af):
    fixed = af.repair_accents
    assert (fixed("Mêre,"), fixed("reen"), fixed("huis"), fixed("wêreld")) == ("Môre,", "reën", "huis", "wêreld")
    assert fixed("Pretoria") == "Pretoria" and fixed("xêqz") == "xêqz"


def test_misread_exclamation_marks(af):
    assert (af.repair("neel”"), af.repair("skool"), af.repair("Mêre")) == ("nee!”", "skool", "Môre")
