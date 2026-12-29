"""Finds lettering on pages Tesseract's own layout step gives up on.

Borders, crop marks and drawings make Tesseract discard large, sparse print, as
in a picture book. So: find the connected shapes on the page, keep the ones that
line up like letters, and cut out each line of text on its own, with the artwork
around it erased.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

WORK = 1400          # shapes are found on a copy this big, then cut from the original


@dataclass
class Strip:
    """One line of text: black on white, nothing else in the picture."""
    image: Image.Image
    x: int               # where its corner was on the page
    y: int
    capital: float       # height of its tall letters, in page pixels


def shapes(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Connected shapes in a yes/no image: a label for every pixel (0 is none) and
    boxes[label] = x0, y0, x1, y1."""
    h, w = mask.shape
    edge = np.diff(np.pad(mask.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    rows, starts = np.nonzero(edge == 1)
    ends = np.nonzero(edge == -1)[1]
    n = len(rows)
    if not n:
        return np.zeros((h, w), np.int32), np.zeros((1, 4), int)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(rows, np.arange(h + 1)).tolist()
    s, e = starts.tolist(), ends.tolist()
    for y in range(1, h):                        # join runs that touch the row above
        i, j = first[y - 1], first[y]
        while i < first[y] and j < first[y + 1]:
            if s[i] <= e[j] and s[j] <= e[i]:
                a, b = find(i), find(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    roots = np.array([find(i) for i in range(n)])
    names, lab = np.unique(roots, return_inverse=True)
    lab = lab.reshape(-1) + 1
    boxes = np.zeros((len(names) + 1, 4), int)
    boxes[:, :2] = max(h, w)
    np.minimum.at(boxes[:, 0], lab, starts)
    np.minimum.at(boxes[:, 1], lab, rows)
    np.maximum.at(boxes[:, 2], lab, ends)
    np.maximum.at(boxes[:, 3], lab, rows + 1)
    out = np.zeros(h * w + 1, np.int32)          # paint runs by adding at the start and undoing at the end
    np.add.at(out, rows * w + starts, lab)
    np.add.at(out, rows * w + ends, -lab)
    return np.cumsum(out[:-1]).reshape(h, w).astype(np.int32), boxes


def letter_rows(boxes: np.ndarray, page_h: int, page_w: int) -> list[np.ndarray]:
    """Group letter-sized shapes that sit side by side into lines of text."""
    w, h = boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]
    ok = (h >= 9) & (h <= page_h * 0.16) & (w <= h * 4) & (h <= w * 14) & (w <= page_w * 0.2)
    ok[0] = False
    ids = np.nonzero(ok)[0]
    if len(ids) > 6000:
        return []
    groups = side_by_side(boxes, ids)
    # A drawing beside the text can tie two lines together. Take out whatever stands
    # far taller than its neighbours, then group again.
    fits = [g[h[g] <= np.median(h[g]) * 2.3] for g in groups]
    return side_by_side(boxes, np.concatenate(fits)) if fits else []


def side_by_side(boxes: np.ndarray, ids: np.ndarray) -> list[np.ndarray]:
    h = boxes[:, 3] - boxes[:, 1]
    ids = ids[np.argsort(boxes[ids, 0])]
    b, hh = boxes[ids], h[ids]
    parent = list(range(len(ids)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(ids)):
        near = np.arange(i + 1, min(len(ids), i + 400))
        big = np.maximum(hh[i], hh[near])
        small = np.minimum(hh[i], hh[near])
        shared = np.minimum(b[i, 3], b[near, 3]) - np.maximum(b[i, 1], b[near, 1])
        gap = b[near, 0] - b[i, 2]
        for j in near[(shared >= small * 0.45) & (big <= small * 2.6) & (gap < big * 1.1) & (gap > -small * 0.4)]:
            parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(ids)):
        groups.setdefault(find(i), []).append(i)
    return [ids[g] for g in groups.values() if len(g) >= 2]


def strips(grey: Image.Image) -> list[Strip]:
    k = min(1.0, WORK / max(grey.size))
    small = grey.resize((round(grey.width * k), round(grey.height * k)), Image.LANCZOS) if k < 1 else grey
    g = np.asarray(small, np.int16)
    around = np.asarray(small.filter(ImageFilter.BoxBlur(max(small.size) // 22)), np.int16)
    full = np.asarray(grey)
    found = []
    for dark in (True, False):                   # black on white, then white on a coloured band
        lab, boxes = shapes(g < around - 28 if dark else (g > around + 28) & (around < 185))  # not the paper beside black print
        mid = (boxes[:, :2] + boxes[:, 2:]) / 2
        for ids in letter_rows(boxes, *g.shape):
            x0, y0 = boxes[ids, :2].min(0)
            x1, y1 = boxes[ids, 2:].max(0)
            tall = np.percentile(boxes[ids, 3] - boxes[ids, 1], 75)
            up = tall * 0.45                     # room for dots and accents, which are shapes of their own
            tiny = (boxes[:, 3] - boxes[:, 1] <= tall * 0.6) & (boxes[:, 2] - boxes[:, 0] <= tall * 1.2)
            extra = np.nonzero(tiny & (mid[:, 0] > x0) & (mid[:, 0] < x1 + tall * 0.7)
                               & (mid[:, 1] > y0 - up) & (mid[:, 1] < y1))[0]
            keep = np.zeros(len(boxes), bool)
            keep[ids] = True
            keep[extra[extra > 0]] = True
            y0, x1, y1 = min(y0, boxes[keep, 1].min()), max(x1, boxes[keep, 2].max()), max(y1, boxes[keep, 3].max())
            found.append((y0, x0, y1, x1, tall, dark, keep[lab[y0:y1, x0:x1]]))
    if len(found) > 250:
        return []            # texture, not text
    found.sort(key=lambda f: (f[0] + f[2], f[1]))
    out = []
    for y0, x0, y1, x1, tall, dark, mask in found:
        box = [round(v / k) for v in (x0, y0, x1, y1)]
        crop = full[box[1]:box[3], box[0]:box[2]]
        m = Image.fromarray(mask).convert("L").resize((crop.shape[1], crop.shape[0]))
        m = np.asarray(m.filter(ImageFilter.MaxFilter(2 * round(1.5 / k) + 1))) > 100   # keep soft edges
        if not dark:
            crop = 255 - crop
        inside = crop[m]
        if not inside.size:
            continue
        lo, hi = np.percentile(inside, 5), np.percentile(inside, 97)
        crop = np.where(m, np.clip((crop - lo) / max(hi - lo, 1) * 255, 0, 255), 255).astype(np.uint8)
        out.append(Strip(Image.fromarray(crop), box[0], box[1], tall / k))
    return out
