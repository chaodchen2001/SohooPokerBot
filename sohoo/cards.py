"""Poker card recognition using fixed table geometry + glyph templates.

The mirrored table layout is fixed, so the hole cards and the five community
card slots can be addressed directly.  Rank / suit glyphs are segmented with
OpenCV, normalised, and matched against templates generated from reference
screenshots (see ``scripts/build_templates.py``).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# Design-space geometry measured on a 1324x688 capture of the mirrored window.
DESIGN_W, DESIGN_H = 1324.0, 688.0

HOLE_BOXES = [
    # left card (partly covered by the right card), right card
    (586.0, 466.0, 74.0, 116.0),
    (649.0, 464.0, 97.0, 118.0),
]
BOARD_X0, BOARD_Y0, BOARD_W, BOARD_H, BOARD_PITCH = 450.0, 307.0, 85.0, 75.0, 86.5

RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
SUITS = ["c", "d", "h", "s"]


@dataclass
class Card:
    rank: str
    suit: str
    rank_score: float = 0.0
    suit_score: float = 0.0

    def __str__(self) -> str:
        return self.rank + {"c": "♣", "d": "♦", "h": "♥", "s": "♠"}[self.suit]

    def acpc(self) -> str:
        return ("T" if self.rank == "10" else self.rank) + self.suit

    def key(self) -> Tuple[str, str]:
        return self.rank, self.suit


def _design_box_to_pixels(box, width: int, height: int):
    sx = width / DESIGN_W
    sy = height / DESIGN_H
    x, y, w, h = box
    return (int(round(x * sx)), int(round(y * sy)), int(round(w * sx)), int(round(h * sy)))


def board_box_design(index: int):
    return (
        BOARD_X0 + index * BOARD_PITCH,
        BOARD_Y0,
        BOARD_W,
        BOARD_H,
    )


# ------------------------------------------------------------------ glyph cuts
def extract_glyphs(card_bgr: np.ndarray, kind: str, scale: float = 1.0):
    """Return (rank_glyph, suit_glyph) grayscale crops, or None for a part."""
    s = max(scale, 0.1)
    if kind == "hole":
        rank_band = (0, 0, int(56 * s), int(46 * s))
        suit_band = (0, int(44 * s), int(42 * s), int(80 * s))
        rank_area = (60 * s * s, 700 * s * s)
        suit_area = (60 * s * s, 400 * s * s)
        rank_h = (15 * s, 40 * s)
        suit_h = (9 * s, 28 * s)
    else:
        rank_band = (0, 0, int(52 * s), int(26 * s))
        suit_band = (0, int(25 * s), int(36 * s), int(46 * s))
        rank_area = (40 * s * s, 400 * s * s)
        suit_area = (50 * s * s, 260 * s * s)
        rank_h = (14 * s, 24 * s)
        suit_h = (8 * s, 18 * s)
    h, w = card_bgr.shape[:2]

    def part(band, area_range, h_range, want_touch=False):
        rx0, ry0, rx1, ry1 = band
        roi = card_bgr[ry0 : min(ry1, h), rx0 : min(rx1, w)]
        if roi.size == 0:
            return None
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, th = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        n, _, stats, _ = cv2.connectedComponentsWithStats(th, 8)
        comps = []
        for i in range(1, n):
            xx, yy, ww, hh, area = stats[i]
            if xx + ww >= roi.shape[1] - 1 or yy + hh >= roi.shape[0] - 1:
                continue
            if not (area_range[0] <= area <= area_range[1]):
                continue
            if not (h_range[0] <= hh <= h_range[1]):
                continue
            if ww < 3 * s:
                continue
            comps.append((int(xx), int(yy), int(ww), int(hh), int(area)))
        if not comps:
            return None
        xs = [c[0] for c in comps]
        ys = [c[1] for c in comps]
        xe = [c[0] + c[2] for c in comps]
        ye = [c[1] + c[3] for c in comps]
        bx, by = min(xs), min(ys)
        bw, bh = max(xe) - bx, max(ye) - by
        if bw <= 0 or bh <= 0:
            return None
        return gray[by : by + bh, bx : bx + bw]

    return part(rank_band, rank_area, rank_h), part(suit_band, suit_area, suit_h)


def normalize_glyph(glyph: np.ndarray, size: int) -> np.ndarray:
    resized = cv2.resize(glyph, (size, size), interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(resized, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return (binary.astype(np.float32) / 255.0).reshape(-1)


def glyph_white_fraction(frame: np.ndarray, box) -> float:
    h, w = frame.shape[:2]
    x, y, bw, bh = _design_box_to_pixels(box, w, h)
    crop = frame[y : y + bh, x : x + bw]
    if crop.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 100)
    return float(mask.mean())


# ---------------------------------------------------------------------- engine
class CardRecognizer:
    def __init__(self, template_path: Optional[str] = None):
        if template_path is None:
            template_path = os.path.join(os.path.dirname(__file__), "templates", "card_templates.npz")
        data = np.load(template_path, allow_pickle=True)
        self.hole_rank: Dict[str, List[np.ndarray]] = self._group(data, "hole_rank")
        self.board_rank: Dict[str, List[np.ndarray]] = self._group(data, "board_rank")
        self.hole_suit: Dict[str, List[np.ndarray]] = self._group(data, "hole_suit")
        self.board_suit: Dict[str, List[np.ndarray]] = self._group(data, "board_suit")
        self.all_hole_ranks = set(self.hole_rank)
        self.all_board_ranks = set(self.board_rank)

    @staticmethod
    def _group(data, prefix: str) -> Dict[str, List[np.ndarray]]:
        out: Dict[str, List[np.ndarray]] = {}
        ranks = data[f"{prefix}_labels"]
        feats = data[f"{prefix}_feats"]
        for label, feat in zip(ranks, feats):
            out.setdefault(str(label), []).append(feat)
        return out

    # ----------------------------------------------------------- classification
    @staticmethod
    def _best(feature: np.ndarray, templates: Dict[str, List[np.ndarray]]):
        scored = []
        for label, feats in templates.items():
            d = min(float(np.mean((feature - t) ** 2)) for t in feats)
            scored.append((d, label))
        scored.sort()
        return scored

    def _rank_candidates(self, kind: str) -> Dict[str, List[np.ndarray]]:
        if kind == "hole":
            return self.hole_rank
        # Community cards use the community templates whenever we have them,
        # otherwise fall back to the same rank rendered on a hole card.
        cands = dict(self.board_rank)
        for rank in self.hole_rank:
            if rank not in cands:
                cands[rank] = self.hole_rank[rank]
        return cands

    def classify_rank(self, glyph: np.ndarray, kind: str) -> Optional[Tuple[str, float]]:
        if glyph is None:
            return None
        feature = normalize_glyph(glyph, 32)
        scored = self._best(feature, self._rank_candidates(kind))
        if not scored:
            return None
        d, label = scored[0]
        return label, d

    def classify_suit(self, glyph: np.ndarray, kind: str) -> Optional[Tuple[str, float]]:
        if glyph is None:
            return None
        feature = normalize_glyph(glyph, 24)
        templates = self.hole_suit if kind == "hole" else self.board_suit
        if not templates:
            templates = self.hole_suit or self.board_suit
        scored = self._best(feature, templates)
        if not scored:
            return None
        d, label = scored[0]
        return label, d

    def _read_card(self, crop: np.ndarray, kind: str, scale: float) -> Optional[Card]:
        rank_glyph, suit_glyph = extract_glyphs(crop, kind, scale)
        rank = self.classify_rank(rank_glyph, kind)
        suit = self.classify_suit(suit_glyph, kind)
        if rank is None or suit is None:
            return None
        return Card(rank[0], suit[0], rank_score=rank[1], suit_score=suit[1])

    # --------------------------------------------------------------- public API
    def read_hole(self, frame: np.ndarray) -> Optional[Tuple[Card, Card]]:
        h, w = frame.shape[:2]
        scale = w / DESIGN_W
        cards: List[Card] = []
        for box in HOLE_BOXES:
            x, y, bw, bh = _design_box_to_pixels(box, w, h)
            crop = frame[y : y + bh, x : x + bw]
            if crop.size == 0:
                return None
            # cards must actually be there
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            white = (hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 100)
            if float(white.mean()) < 0.25:
                return None
            card = self._read_card(crop, "hole", scale)
            if card is None:
                return None
            cards.append(card)
        # identical cards cannot be valid in a real deal
        if cards[0].key() == cards[1].key():
            return None
        return cards[0], cards[1]

    def read_board(self, frame: np.ndarray) -> List[Card]:
        h, w = frame.shape[:2]
        scale = w / DESIGN_W
        cards: List[Card] = []
        for i in range(5):
            box = board_box_design(i)
            x, y, bw, bh = _design_box_to_pixels(box, w, h)
            crop = frame[y : y + bh, x : x + bw]
            if crop.size == 0:
                break
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            white = (hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 100)
            # empty slots are green felt / table text, far below this threshold
            if float(white.mean()) < 0.30:
                break
            card = self._read_card(crop, "board", scale)
            if card is None:
                # a visible card that we cannot read: stop to avoid bogus streets
                break
            cards.append(card)
        return cards

    def board_count(self, frame: np.ndarray) -> int:
        return len(self.read_board(frame))
