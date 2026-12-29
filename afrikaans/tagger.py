"""Part-of-speech tagger: an averaged perceptron that takes hints from the dictionary."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from .text import normalise


class Tagger:
    def __init__(self, tags: dict[str, set[str]], weights=None, sure=None, lemmas=None):
        self.tags = tags              # what the dictionaries say each word can be
        self.w = weights or {}
        self.sure = sure or {}        # words that are nearly always one tag
        self.lemmas = lemmas or {}    # "form|UPOS" -> lemma, from the treebank
        self.classes: set[str] = {t for f in self.w.values() for t in f} | set(self.sure.values())

    def _features(self, i, words, raw, t1, t2):
        w = words[i]
        d = "|".join(sorted(self.tags.get(w, ()))) or "?"
        prev, nxt = (words[i - 1] if i else "<s>"), (words[i + 1] if i + 1 < len(words) else "</s>")
        nd = "|".join(sorted(self.tags.get(nxt, ()))) or "?"
        return [
            "b", f"w{w}", f"s3{w[-3:]}", f"s2{w[-2:]}", f"s4{w[-4:]}", f"p2{w[:2]}", f"d{d}", f"d{d}t{t1}",
            f"t{t1}", f"t{t1}{t2}", f"t{t1}w{w}", f"pw{prev}", f"nw{nxt}", f"nw{nxt}w{w}", f"ns{nxt[-3:]}", f"nd{nd}",
            f"cap{raw[i][:1].isupper() and i > 0}", f"caps3{raw[i][:1].isupper() and i > 0}{w[-3:]}",
            f"dig{w[:1].isdigit()}", f"al{w[:1].isalpha()}",
        ]

    def _best(self, feats) -> str:
        score = defaultdict(float)
        for f in feats:
            for t, v in self.w.get(f, {}).items():
                score[t] += v
        return max(self.classes, key=lambda t: (score[t], t))

    def tag(self, raw: list[str]) -> list[str]:
        words = [normalise(w) for w in raw]
        out, t1, t2 = [], "<s>", "<s>"
        for i, w in enumerate(words):
            t = self.sure.get(w)
            if not t:
                t = self._best(self._features(i, words, raw, t1, t2))
            out.append(t)
            t1, t2 = t, t1
        return out

    def train(self, sents, epochs, rng) -> None:
        counts = defaultdict(lambda: defaultdict(int))
        for s in sents:
            for w, t in s:
                counts[normalise(w)][t] += 1
                self.classes.add(t)
        for w, c in counts.items():
            t, n = max(c.items(), key=lambda x: x[1])
            if sum(c.values()) >= 20 and n / sum(c.values()) >= 0.98:
                self.sure[w] = t
        w8, total, stamp, step = defaultdict(lambda: defaultdict(float)), defaultdict(float), defaultdict(int), 0
        self.w = w8
        for e in range(epochs):
            rng.shuffle(sents)
            wrong = n = 0
            for s in sents:
                raw = [w for w, _ in s]
                words = [normalise(w) for w in raw]
                t1 = t2 = "<s>"
                for i, (w, gold) in enumerate(s):
                    t = self.sure.get(words[i])
                    if not t:
                        step += 1
                        n += 1
                        feats = self._features(i, words, raw, t1, t2)
                        t = self._best(feats)
                        if t != gold:
                            wrong += 1
                            for f in feats:
                                for tag, v in ((gold, 1.0), (t, -1.0)):
                                    total[f, tag] += (step - stamp[f, tag]) * w8[f][tag]
                                    stamp[f, tag] = step
                                    w8[f][tag] += v
                    t1, t2 = t, t1
            print(f"  tagger epoch {e + 1}: {wrong / n:.1%} of ambiguous training words wrong", flush=True)
        self.w = {}
        for f, tags in w8.items():
            avg = {t: round((total[f, t] + (step - stamp[f, t]) * v) / step, 3) for t, v in tags.items()}
            avg = {t: v for t, v in avg.items() if abs(v) >= 0.02}
            if avg:
                self.w[f] = avg

    def save(self, path: Path, lemmas: dict[str, str]) -> None:
        path.write_text(json.dumps({"weights": self.w, "sure": self.sure, "lemmas": lemmas}, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path, tags) -> "Tagger":
        d = json.loads(path.read_text())
        return cls(tags, d["weights"], d["sure"], d["lemmas"])
