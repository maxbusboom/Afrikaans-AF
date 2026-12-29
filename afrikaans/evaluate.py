"""Score the splitter, tagger and dictionary coverage on data they were not trained on.

    uv run python -m afrikaans.evaluate [-v]
"""
from __future__ import annotations

import sys
from collections import Counter

from .analyser import Analyser
from .build import SRC, read_conllu, splitter_data
from .text import normalise


def evaluate(verbose: bool = False) -> dict:
    a = Analyser()
    _, test, _, whole = splitter_data(SRC / "aucopro.zip")
    exact = bounds = tp = fp = fn = 0
    calib = Counter()
    misses = []

    def cuts(path):
        """End position of each part and of each linker."""
        out, at = set(), 0
        for x in path[:-1]:
            at += len(x)
            out.add(at)
        return out

    for word, gold in test:
        got = a._compound(word, word)
        path = [word]
        if got:
            path, prev = [], False
            for p in got.parts:
                if p["role"] == "part" and prev:
                    path.append("")
                path.append(p["text"])
                prev = p["role"] == "part"
            band = int(got.confidence * 10) / 10
            calib[band, path == gold] += 1
        exact += path == gold
        bounds += [p for p in path[::2]] == gold[::2]
        g, h = cuts(gold), cuts(path)
        tp, fp, fn = tp + len(g & h), fp + len(h - g), fn + len(g - h)
        if path != gold:
            misses.append((word, "+".join(filter(None, gold)), "+".join(filter(None, path))))
    kept = sum(a._compound(w, w) is None for w in whole)
    r = {"split_exact": exact / len(test), "split_precision": tp / (tp + fp), "split_recall": tp / (tp + fn),
         "simple_left_whole": kept / len(whole), "n_compounds": len(test), "n_simple": len(whole)}
    r["calibration"] = {b: (calib[b, True] / (calib[b, True] + calib[b, False]), calib[b, True] + calib[b, False])
                        for b in sorted({b for b, _ in calib})}

    tok = tag = lem = n = tok_n = 0
    kinds, types = Counter(), {}
    for text, sent in read_conllu(SRC / "test.conllu"):
        got = [t for t in a.analyse(text) if t.kind != "space"]
        spans, at = {}, 0
        for form, lemma, upos in sent:
            at = text.index(form, at)
            spans[at, at + len(form)] = (form, lemma, upos)
            at += len(form)
        tok_n += len(spans)
        for t in got:
            hit = spans.get((t.start, t.end))
            if hit:
                tok += 1
                tag += hit[2] == t.upos
                if hit[2] not in ("PUNCT", "SYM"):
                    n += 1
                    lem += normalise(hit[1]) == normalise(t.lemma)
                if t.kind == "word" and hit[2] not in ("PROPN", "X"):
                    kinds[t.status] += 1
                    types[normalise(hit[0])] = t.status
    r |= {"tokens_right": tok / tok_n, "upos": tag / tok_n, "lemma": lem / n,
          "running_words": {k: v / sum(kinds.values()) for k, v in kinds.most_common()},
          "distinct_words": {k: v / len(types) for k, v in Counter(types.values()).most_common()}}
    if verbose:
        for m in misses[:60]:
            print("  %-30s gold %-32s got %s" % m)
        for s in ("listed", "partial", "unknown"):
            print(s, [w for w, k in types.items() if k == s][:50])
    return r


if __name__ == "__main__":
    for k, v in evaluate("-v" in sys.argv).items():
        if isinstance(v, dict):
            print(k)
            for x, y in v.items():
                print(f"    {x}: {y[0]:.1%} right of {y[1]}" if isinstance(y, tuple) else f"    {x}: {y:.1%}")
        else:
            print(f"{k}: {v:.1%}" if isinstance(v, float) else f"{k}: {v}")
