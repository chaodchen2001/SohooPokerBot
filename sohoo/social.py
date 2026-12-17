"""Spatial click dispersion (NumPy/SciPy) and social actions."""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import entropy as scipy_entropy
from scipy.stats import qmc


@dataclass
class PxRect:
    x0: float
    y0: float
    x1: float
    y1: float

    def clamp(self, x: float, y: float) -> Tuple[float, float]:
        return min(max(x, self.x0), self.x1), min(max(y, self.y0), self.y1)


class SpatialClicker:
    """Keeps action clicks jittered and emits low-discrepancy "idle" clicks.

    Every click (action or harmless idle click) is recorded on a coarse grid.
    The resulting Shannon entropy is logged so the spatial dispersion is
    measurable, and idle clicks are chosen to maximise that entropy.
    """

    def __init__(self, seed: Optional[int] = None):
        self.rng = random.Random(seed)
        self.sobol = qmc.Sobol(d=2, scramble=True, seed=seed)
        self.grid_w, self.grid_h = 16, 9
        self.counts = np.zeros((self.grid_h, self.grid_w), dtype=np.float64)
        self.total = 0
        self.history: List[Tuple[float, float]] = []

    def entropy(self) -> float:
        s = self.counts.sum()
        if s <= 0:
            return 0.0
        return float(scipy_entropy((self.counts / s).ravel(), base=2))

    def record(self, nx: float, ny: float) -> None:
        gx = min(self.grid_w - 1, max(0, int(nx * self.grid_w)))
        gy = min(self.grid_h - 1, max(0, int(ny * self.grid_h)))
        self.counts[gy, gx] += 1.0
        self.total += 1
        self.history.append((nx, ny))
        if len(self.history) > 5000:
            self.history = self.history[-2000:]

    def _grid_entropy_after(self, nx: float, ny: float) -> float:
        gx = min(self.grid_w - 1, max(0, int(nx * self.grid_w)))
        gy = min(self.grid_h - 1, max(0, int(ny * self.grid_h)))
        tmp = self.counts.copy()
        tmp[gy, gx] += 1.0
        s = tmp.sum()
        return float(scipy_entropy((tmp / s).ravel(), base=2))

    def jitter_inside_button(self, x0: float, y0: float, x1: float, y1: float) -> Tuple[float, float]:
        """Pick an interior point of a button using a scrambled Sobol sequence."""
        w = x1 - x0
        h = y1 - y0
        if w <= 0 or h <= 0:
            return (x0 + x1) / 2.0, (y0 + y1) / 2.0
        # keep away from the rounded corners / border (coordinates here are
        # normalised to the mirrored window, so w/h are far below 1.0)
        sx0, sy0 = x0 + 0.20 * w, y0 + 0.20 * h
        sx1, sy1 = x1 - 0.20 * w, y1 - 0.20 * h
        u, v = self._next_sobol()
        x = sx0 + u * (sx1 - sx0)
        y = sy0 + v * (sy1 - sy0)
        return min(max(x, x0), x1), min(max(y, y0), y1)

    def _next_sobol(self) -> Tuple[float, float]:
        # scipy's Sobol object returns a 2-D point
        pt = self.sobol.random(1)[0]
        return float(pt[0]), float(pt[1])

    def pick_idle_point(self, safe_rects: Sequence[PxRect], candidates: int = 24) -> Optional[Tuple[float, float]]:
        """Pick an idle point without always taking the same maximum-entropy cell.

        Idle clicks are meant to look like a human's incidental clicks.  Using
        only the single best entropy candidate (plus a Sobol sequence) made
        startups look repetitive.  Sample the safe rectangles, use uniform
        random coordinates, then choose randomly among the best few candidates
        to keep dispersion without producing a fixed/cyclic path.
        """
        if not safe_rects:
            return None
        scored = []
        for _ in range(candidates):
            rect = safe_rects[self.rng.randrange(len(safe_rects))]
            u = self.rng.random()
            v = self.rng.random()
            x = rect.x0 + u * (rect.x1 - rect.x0)
            y = rect.y0 + v * (rect.y1 - rect.y0)
            e = self._grid_entropy_after(x, y)
            scored.append((e, x, y))
        if not scored:
            return None
        scored.sort(key=lambda item: item[0], reverse=True)
        # Randomly choose among the best few, rather than always the single
        # highest-entropy point.
        pool = scored[: min(4, len(scored))]
        chosen = self.rng.choice(pool)
        return chosen[1], chosen[2]


class SocialManager:
    """Schedules chat / emote actions while it is not our turn."""

    PHRASES = [
        "上頭了？",
        "玩的不錯！",
        "祝好運！",
        "謝謝！",
        "放馬過來啊！",
        "棄得漂亮！",
        "搞快點！",
        "想偷我的雞？",
        "不吃眼前虧！",
        "拜拜！",
        "小意思！",
    ]
    EMOTES = ["生氣", "挑釁", "打招呼", "思考", "貪婪", "無聊", "沮喪", "高興"]

    def __init__(self, enabled: bool = True, seed: Optional[int] = None):
        self.enabled = enabled
        self.rng = random.Random(seed)
        self.pending_type: Optional[str] = None  # 'chat' | 'emote'
        self.used: set = set()
        self.last_sent_at = 0.0
        self.next_plan_hand: Optional[int] = None
        self.sent_count = {"chat": 0, "emote": 0}

    def plan_for_hand(self, hand_number: int, hands_total: int) -> None:
        if not self.enabled:
            return
        if self.pending_type is not None:
            return
        # Each hand independently decides whether to be social, and the kind
        # (random chat / random emote) is chosen independently as well.
        if self.rng.random() < 0.14:
            self.pending_type = self.rng.choice(["chat", "emote"])

    def ready(self, now: float, cooldown: float = 12.0) -> bool:
        return (
            self.pending_type is not None
            and now - self.last_sent_at >= cooldown
        )

    def take_pending(self) -> Optional[str]:
        return self.pending_type

    def mark_done(self, kind: str) -> None:
        self.used.add(kind)
        self.sent_count[kind] += 1
        self.last_sent_at = time.monotonic()
        self.pending_type = None
