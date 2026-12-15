#!/usr/bin/env python3
"""Rebuild the card glyph templates from labelled screenshots.

Run from the project root:
    python3 scripts/build_templates.py

Sources:
  * temp/*.png          - the reference screenshots supplied with the project
  * scripts/assets/*    - two live captures used for ranks missing from the refs

The generated templates are normalised binary glyphs, so the game can render
the same card at a different size without breaking recognition.
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sohoo.cards import extract_glyphs, normalize_glyph  # noqa: E402

REF_HL = (698, 543, 73, 114)
REF_HR = (761, 540, 95, 118)
LIVE_HL = (586, 466, 72, 116)
LIVE_HR = (649, 464, 95, 118)
REF_BOARD = [(562, 383, 85, 74), (649, 383, 79, 74), (735, 383, 77, 74), (825, 383, 75, 74)]
LIVE_BOARD = [(450, 307, 85, 75), (537, 307, 79, 75), (623, 307, 77, 74), (707, 307, 79, 74)]


def items():
    out = []

    def add(path, box, kind, rank, suit, tag):
        out.append(dict(path=path, box=box, kind=kind, rank=rank, suit=suit, tag=tag))

    # ---- reference screenshots
    for i, (r, s) in enumerate([("10", "h"), ("8", "s"), ("2", "d")]):
        add("temp/my_turn.png", REF_BOARD[i], "board", r, s, f"b{i}")
    add("temp/my_turn.png", REF_HL, "hole", "K", "d", "h0")
    add("temp/my_turn.png", REF_HR, "hole", "7", "h", "h1")

    for i, (r, s) in enumerate([("10", "s"), ("7", "d"), ("3", "d")]):
        add("temp/my_turn2.png", REF_BOARD[i], "board", r, s, f"b{i}")
    add("temp/my_turn2.png", REF_HL, "hole", "4", "h", "h0")
    add("temp/my_turn2.png", REF_HR, "hole", "A", "s", "h1")

    add("temp/bet.png", REF_HL, "hole", "J", "d", "h0")
    add("temp/bet.png", REF_HR, "hole", "10", "c", "h1")
    add("temp/tap_palyer.png", REF_HL, "hole", "K", "c", "h0")
    add("temp/tap_palyer.png", REF_HR, "hole", "2", "h", "h1")
    add("temp/chat.png", REF_HL, "hole", "3", "h", "h0")
    add("temp/chat.png", REF_HR, "hole", "8", "c", "h1")

    for i, (r, s) in enumerate([("5", "h"), ("3", "h"), ("10", "h")]):
        add("temp/tap_palyer.png", REF_BOARD[i], "board", r, s, f"b{i}")

    # ---- live captures
    add("scripts/assets/poll_9.png", LIVE_HL, "hole", "6", "c", "h0")
    add("scripts/assets/poll_9.png", LIVE_HR, "hole", "9", "h", "h1")
    for i, (r, s) in enumerate([("Q", "d"), ("Q", "c"), ("7", "d"), ("4", "s")]):
        add("scripts/assets/poll_29.png", LIVE_BOARD[i], "board", r, s, f"b{i}")
    return out


def manual_glyphs():
    """Small showdown cards / face cards that the automatic segmenter cannot cut."""
    return [
        # Q♥ from the showdown in poll_29 (hole card art)
        dict(path="scripts/assets/poll_29.png", rank_box=(883, 472, 19, 27), suit_box=(881, 504, 18, 15),
             kind="hole", rank="Q", suit="h", tag="hQmanual"),
        # 5♣ from the same showdown
        dict(path="scripts/assets/poll_29.png", rank_box=(833, 132, 17, 25), suit_box=(835, 162, 15, 16),
             kind="hole", rank="5", suit="c", tag="h5manual"),
        # J♣ community card (dimmed reference)
        dict(path="temp/tap_palyer.png", rank_box=(825, 388, 19, 19), suit_box=(826, 411, 17, 14),
             kind="board", rank="J", suit="c", tag="bJmanual"),
        # Q♥ hole suit can only come from a hole card; Q/5 ranks come from small showdown cards.
    ]


def main():
    buckets = {
        "hole_rank": ([], []),
        "board_rank": ([], []),
        "hole_suit": ([], []),
        "board_suit": ([], []),
    }
    cache = {}

    def load(path):
        if path not in cache:
            img = cv2.imread(path)
            if img is None:
                raise FileNotFoundError(path)
            cache[path] = img
        return cache[path]

    for it in items():
        img = load(it["path"])
        x, y, w, h = it["box"]
        crop = img[y : y + h, x : x + w]
        rank_glyph, suit_glyph = extract_glyphs(crop, it["kind"])
        if rank_glyph is None or suit_glyph is None:
            print("SKIP (glyph extraction failed):", it["path"], it["tag"], it["rank"], it["suit"])
            continue
        buckets[f"{it['kind']}_rank"][0].append(it["rank"])
        buckets[f"{it['kind']}_rank"][1].append(normalize_glyph(rank_glyph, 32))
        buckets[f"{it['kind']}_suit"][0].append(it["suit"])
        buckets[f"{it['kind']}_suit"][1].append(normalize_glyph(suit_glyph, 24))
        print("ok:", it["path"], it["tag"], it["rank"], it["suit"])

    for m in manual_glyphs():
        img = load(m["path"])
        rank_crop = cv2.cvtColor(img[m["rank_box"][1]:m["rank_box"][1] + m["rank_box"][3],
                                       m["rank_box"][0]:m["rank_box"][0] + m["rank_box"][2]],
                                 cv2.COLOR_BGR2GRAY)
        suit_crop = cv2.cvtColor(img[m["suit_box"][1]:m["suit_box"][1] + m["suit_box"][3],
                                       m["suit_box"][0]:m["suit_box"][0] + m["suit_box"][2]],
                                 cv2.COLOR_BGR2GRAY)
        buckets[f"{m['kind']}_rank"][0].append(m["rank"])
        buckets[f"{m['kind']}_rank"][1].append(normalize_glyph(rank_crop, 32))
        buckets[f"{m['kind']}_suit"][0].append(m["suit"])
        buckets[f"{m['kind']}_suit"][1].append(normalize_glyph(suit_crop, 24))
        print("manual ok:", m["path"], m["tag"], m["rank"], m["suit"])

    out = {}
    for name, (labels, feats) in buckets.items():
        out[f"{name}_labels"] = np.array(labels)
        out[f"{name}_feats"] = np.stack(feats) if feats else np.zeros((0, 0), dtype=np.float32)
        print(name, "examples:", len(labels), "labels:", sorted(set(labels)))
    target = os.path.join("sohoo", "templates", "card_templates.npz")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    np.savez_compressed(target, **out)
    print("wrote", target)


if __name__ == "__main__":
    main()
