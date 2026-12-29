"""Compound splitter: a semi-Markov model over parts and linking morphemes.

It scores every way of cutting a word into parts joined by a linker ('' in
huis+werk, 's' in staat+s+hoof, 'e' in perd+e+wa) and returns the best. Weights
are learned from the hand-annotated AuCoPro compounds; the features ask whether
dictionaries know each part, how often annotators used it as a first or last
part, and which letters meet at the join.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

LINKERS = ["", "s", "e", "-", "er", "ns", "ens", "n", "ere", "s-", "e-"]
VOWELS = set("aeiouyêëéèîïíôöóûüúâäáà")
MIN_PART, MAX_PART = 2, 22
MARGIN_SCALE = 5.0  # model score units per logit; evaluate.py prints how well it is calibrated


def _bucket(n: int) -> str:
    return "0" if n <= 0 else "1" if n == 1 else "2" if n < 5 else "3" if n < 20 else "4"


class Splitter:
    """`glossed` and `listed` say whether a dictionary or the spelling list has a part."""

    def __init__(self, glossed, listed, weights=None, first=None, last=None):
        self.glossed, self.listed = glossed, listed
        self.w = defaultdict(float, weights or {})
        self.first = first or {}
        self.last = last or {}

    # features -----------------------------------------------------------
    def part_features(self, p: str, role: str, own: int) -> list[str]:
        """own is 1 while training, so a word's own annotation does not vouch for it."""
        n = min(len(p), 12)
        if role == "whole":
            # Judged as if no dictionary had it: that is when the splitter is needed.
            return [f"whole:{min(len(p), 16)}", f"whole:suf:{p[-3:]}", f"whole:pre:{p[:3]}"]
        lex = ("G" if p in self.glossed else "") + ("L" if p in self.listed else "") or "0"
        f = self.first.get(p, 0) - (own if role == "first" else 0)
        l = self.last.get(p, 0) - (own if role == "last" else 0)
        return [
            f"{role}", f"{role}:len{n}", f"{role}:lex{lex}", f"{role}:lex{lex}:len{n}",
            f"{role}:asfirst{_bucket(f)}", f"{role}:aslast{_bucket(l)}",
            f"{role}:lex{lex}:seen{_bucket(max(f, l))}",
            f"vowel:{any(c in VOWELS for c in p)}",
        ]

    def join_features(self, left: str, link: str, right_text: str) -> list[str]:
        """right_text is everything after the linker; only its first letters matter."""
        both = (left + link) in self.listed
        r = right_text
        return [
            f"j:{link}", f"j:{link}:l1{left[-1:]}", f"j:{link}:l2{left[-2:]}", f"j:{link}:l3{left[-3:]}",
            f"j:{link}:r1{r[:1]}", f"j:r2{r[:2]}", f"j:r3{r[:3]}",
            f"j:{link}:{left[-1:]}|{r[:1]}", f"j:{link}:{left[-2:]}|{r[:2]}",
            f"j:{link}:inflected{both}",
        ]

    def score(self, feats: list[str]) -> float:
        w = self.w
        return sum(w.get(f, 0.0) for f in feats)

    # decoding -----------------------------------------------------------
    def decode(self, word: str, k: int = 1, own: int = 0):
        """The k best analyses as (score, [part, linker, part, ...])."""
        n = len(word)
        beam: list[list[tuple[float, list[str]]]] = [[] for _ in range(n + 1)]
        beam[0] = [(0.0, [])]
        final = [(self.score(self.part_features(word, "whole", own)), [word])]
        for i in range(n):
            if not beam[i]:
                continue
            beam[i] = sorted(beam[i], key=lambda x: -x[0])[:k]
            for j in range(i + MIN_PART, min(n, i + MAX_PART) + 1):
                p = word[i:j]
                if p[0] in "-'" or p[-1] in "-'":
                    continue
                if j == n:
                    if i:
                        s = self.score(self.part_features(p, "last", own))
                        final += [(b + s, path + [p]) for b, path in beam[i]]
                    continue
                s = self.score(self.part_features(p, "first", own))
                for link in LINKERS:
                    m = j + len(link)
                    if m > n - MIN_PART or not word.startswith(link, j):
                        continue
                    sj = s + self.score(self.join_features(p, link, word[m:]))
                    beam[m] += [(b + sj, path + [p, link]) for b, path in beam[i]]
        final.sort(key=lambda x: -x[0])
        return final[:k]

    @staticmethod
    def confidence(ranked, path) -> float:
        """How far this analysis is ahead of the best different one, as 0 to 1."""
        own = next(s for s, p in ranked if p == path)
        others = [s for s, p in ranked if p != path]
        return 1 / (1 + math.exp(-(own - max(others)) / MARGIN_SCALE)) if others else 1.0

    # training -----------------------------------------------------------
    def path_features(self, word: str, path: list[str], own: int) -> list[str]:
        if len(path) == 1:
            return self.part_features(word, "whole", own)
        feats, at = [], 0
        for x in range(0, len(path), 2):
            p = path[x]
            feats += self.part_features(p, "last" if x == len(path) - 1 else "first", own)
            at += len(p)
            if x + 1 < len(path):
                at += len(path[x + 1])
                feats += self.join_features(p, path[x + 1], word[at:])
        return feats

    def train(self, data: list[tuple[str, list[str]]], epochs: int, rng) -> None:
        """Averaged structured perceptron."""
        total, stamp, step = defaultdict(float), defaultdict(int), 0

        def bump(f, v):
            total[f] += (step - stamp[f]) * self.w[f]
            stamp[f] = step
            self.w[f] += v

        for e in range(epochs):
            rng.shuffle(data)
            wrong = 0
            for word, gold in data:
                step += 1
                guess = self.decode(word, own=1)[0][1]
                if guess != gold:
                    wrong += 1
                    for f in self.path_features(word, gold, 1):
                        bump(f, 1.0)
                    for f in self.path_features(word, guess, 1):
                        bump(f, -1.0)
            print(f"  splitter epoch {e + 1}: {wrong / len(data):.1%} of training words wrong", flush=True)
        for f in list(self.w):
            total[f] += (step - stamp[f]) * self.w[f]
            self.w[f] = total[f] / step

    def save(self, path: Path) -> None:
        w = {f: round(v, 3) for f, v in self.w.items() if abs(v) >= 0.01}
        path.write_text(json.dumps({"weights": w, "first": self.first, "last": self.last}, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path, glossed, listed) -> "Splitter":
        d = json.loads(path.read_text())
        return cls(glossed, listed, d["weights"], d["first"], d["last"])
