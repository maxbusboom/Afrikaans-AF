"""Rule-based Afrikaans inflection and derivation, run backwards.

Each function proposes candidate base words with a label. Proposals are only
guesses: the caller keeps one only if a dictionary has it, so the rules can be
generous.
"""
from __future__ import annotations

VOWELS = set("aeiouyêëéèîïíôöóûüúâäáà")
PLAIN = set("aeou")

SEPARABLE = [
    "agterna", "agteruit", "vooruit", "omhoog", "omlaag", "terug", "voort", "saam", "teen", "neer",
    "rond", "deur", "onder", "agter", "binne", "buite", "langs", "vas", "weg", "los", "aan", "oor", "voor",
    "mee", "toe", "uit", "by", "in", "op", "om", "af", "na",
]

# prefix/suffix, label, what it does to the meaning
PREFIXES = [
    ("on", "un-, not"), ("her", "re-, again"), ("ver", "forms a verb"), ("be", "forms a verb"),
    ("ont", "de-, un-"), ("oer", "primeval"), ("aarts", "arch-"), ("wan", "mis-"), ("mis", "mis-"),
    ("ge", "collective or repeated action"), ("anti", "anti-"), ("super", "super-"), ("pseudo", "pseudo-"),
    ("inter", "inter-"), ("sub", "sub-"), ("mede", "co-, fellow"), ("oud", "former"), ("nie-", "non-"),
    ("eks-", "ex-"), ("semi", "semi-"), ("multi", "multi-"), ("mikro", "micro-"), ("makro", "macro-"),
    ("elektro", "electro-"), ("bio", "bio-"), ("neo", "neo-"), ("tele", "tele-"), ("foto", "photo-"),
]
SUFFIXES = [
    ("igheid", "-ness"), ("likheid", "-ness"), ("heid", "-ness, -hood"), ("lik", "-ly, -able"), ("baar", "-able"),
    ("loos", "-less"), ("agtig", "-ish, -like"), ("ing", "act or result of"), ("er", "one who, that which"),
    ("aar", "one who"), ("ster", "woman who"), ("skap", "-ship"), ("dom", "-dom"), ("ig", "-y, -ish"),
    ("erig", "-ish, tending to"), ("ery", "-ery, activity"), ("isme", "-ism"), ("is", "-ist"),
    ("saam", "-some"), ("vol", "-ful"), ("vormig", "-shaped"), ("matig", "in the manner of"),
    ("gewys", "by way of"), ("waarts", "-wards"), ("s", "adverb or adjective"), ("te", "-ness, -th"),
]


def stems(x: str) -> list[str]:
    """Undo the spelling changes a vowel ending causes: katt-e > kat, bom-e > boom,
    briew-e > brief, da-e > dag."""
    if not x:
        return []
    out = [x]
    if len(x) > 2 and x[-1] == x[-2] and x[-1] not in VOWELS:
        out.append(x[:-1])                                       # katt > kat
        if x[-1] == "w":
            out.append(x[:-2] + "f")                             # stowwe > stof
    if len(x) > 1 and x[-1] not in VOWELS and x[-2] in PLAIN and (len(x) < 3 or x[-3] != x[-2]):
        long = x[:-1] + x[-2] + x[-1]                            # bom > boom
        out.append(long)
        if x[-1] == "w":
            out.append(long[:-1] + "f")                          # skaw > skaaf
    if x[-1] == "w":
        out.append(x[:-1] + "f")                                 # briew > brief
    if x[-1] in VOWELS:                                          # a lost g
        base = x.replace("û", "u").replace("ê", "e").replace("î", "i").replace("ô", "o")
        out += [x + "g", base + "g"]
        if base[-1] in PLAIN:
            out.append(base + base[-1] + "g")                    # o(ë) > oog
    if x.endswith("ei"):
        out.append(x[:-2] + "eid")
    return out


def _dieresis(x: str) -> str:
    """The ë that starts a syllable after ge- or a vowel is a plain e on its own."""
    return {"ë": "e", "ï": "i", "ö": "o", "ü": "u"}.get(x[:1], x[:1]) + x[1:]


def inflections(w: str) -> list[tuple[str, str, str | None]]:
    """(base, label, expected part of speech) for every way w might be inflected."""
    out: list[tuple[str, str, str | None]] = []

    def add(bases, label, pos=None):
        for b in bases:
            if len(b) > 1 and b != w:
                out.append((b, label, pos))

    # diminutives, singular and plural
    d, plural = (w[:-1], " plural") if w.endswith("ies") else (w, "")
    if d.endswith("'tjie"):
        add([d[:-5]], "diminutive" + plural, "NOUN")
    if d.endswith("etjie"):
        add(stems(d[:-5]), "diminutive" + plural, "NOUN")
    if d.endswith("tjie"):
        add([d[:-4], d[:-3]], "diminutive" + plural, "NOUN")
        if d[-5:-4] in PLAIN:
            add([d[:-5]], "diminutive" + plural, "NOUN")
    elif d.endswith("djie"):
        add([d[:-3]], "diminutive" + plural, "NOUN")
    if d.endswith("mpie"):
        add([d[:-3]], "diminutive" + plural, "NOUN")
    if d.endswith("nkie"):
        add([d[:-3] + "g", d[:-2]], "diminutive" + plural, "NOUN")
    if d.endswith("ie") and len(d) > 4:
        add([d[:-2]] + stems(d[:-2])[1:], "diminutive" + plural, "NOUN")

    # plurals
    if w.endswith("'s"):
        add([w[:-2]], "plural", "NOUN")
    elif w.endswith("s"):
        add([w[:-1]], "plural", "NOUN")
        add([w[:-1]], "partitive (after iets, niks, veel)", "ADJ")
    if w.endswith("ers") and len(w) > 5:
        add(stems(w[:-3]), "plural", "NOUN")
    if w.endswith("ens") and len(w) > 5:
        add([w[:-2], w[:-3]], "plural", "NOUN")
    if w.endswith("ici"):
        add([w[:-3] + "ikus"], "plural", "NOUN")
    if w.endswith("te") and len(w) > 4:
        add([w[:-2]], "plural", "NOUN")
        add([w[:-2]], "attributive", "ADJ")
    if w.endswith(("e", "ë")) and len(w) > 2:
        s = stems(w[:-1])
        add(s, "plural", "NOUN")
        add(s, "attributive", "ADJ")

    # comparison
    if w.endswith("ste") and len(w) > 5:
        add([w[:-3]], "superlative", "ADJ")
    if w.endswith("er") and len(w) > 4:
        add(stems(w[:-2]), "comparative", "ADJ")
        if w.endswith("der"):
            add([w[:-3]], "comparative", "ADJ")

    # verbs
    if w.startswith("ge") and len(w) > 4:
        add([_dieresis(w[2:])], "past participle", "VERB")
        for end in ("te", "de", "e", "t", "d"):
            if w.endswith(end) and len(w) - len(end) > 4:
                add([_dieresis(x) for x in stems(w[2:-len(end)])], "past participle, used as an adjective", "VERB")
    for p in SEPARABLE:
        if w.startswith(p):
            rest = w[len(p):]
            if rest.startswith("ge") and len(rest) > 4:
                add([p + _dieresis(rest[2:])], f"past participle of a separable verb: {p} + ge", "VERB")
            if rest.startswith("te") and len(rest) > 4:
                add([p + rest[2:]], f"infinitive of a separable verb: {p} + te", "VERB")
    for end in ("ende", "end"):
        if w.endswith(end) and len(w) > len(end) + 2:
            add(stems(w[:-len(end)]), "present participle", "VERB")

    # attributive or plural of something itself derived (vriendelikes, blindes)
    if w.endswith("es") and len(w) > 4:
        add(stems(w[:-2]), "adjective used as a plural noun", "ADJ")
    seen, uniq = set(), []
    for item in out:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


def derivations(w: str) -> list[tuple[str, str, str, str]]:
    """(base, affix, meaning, 'prefix' | 'suffix')"""
    out = []
    for p, m in PREFIXES:
        if w.startswith(p) and len(w) - len(p) >= 3:
            out.append((_dieresis(w[len(p):].lstrip("-")), p, m, "prefix"))
    for s, m in SUFFIXES:
        if w.endswith(s) and len(w) - len(s) >= 3:
            cut = w[:-len(s)]
            for b in (stems(cut) if s[0] in VOWELS else [cut, cut + "e"]):
                out.append((b, s, m, "suffix"))
    return out
