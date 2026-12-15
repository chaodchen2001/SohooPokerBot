"""Read player seats, stacks, dealer button, blinds and action order.

The six seats of the fixed 6-max table are laid out clockwise as

    BR -> BL(hero) -> L -> TL -> TR -> R -> BR

(observed directly from the mirrored window).  The dealer button is a small
white "D" disc next to the button player's avatar; the SB/BB labels are also
rendered on their avatars.  We use both sources so the positions remain
identifiable even when OCR misses one small label.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .ocr import TextItem, amount_only, compact

HERO_SEAT = "BL"
# clockwise, starting at the bottom-right seat
SEAT_ORDER = ["BR", "BL", "L", "TL", "TR", "R"]

# regions are (x0, x1, y0, y1) normalised to the captured window
LABEL_ZONES = {
    "TL": (0.26, 0.44, 0.13, 0.40),
    "TR": (0.56, 0.74, 0.13, 0.40),
    "R": (0.76, 0.92, 0.40, 0.66),
    "BR": (0.56, 0.76, 0.58, 0.90),
    "BL": (0.26, 0.44, 0.58, 0.90),
    "L": (0.10, 0.27, 0.40, 0.68),
}
STACK_ZONES = {
    "TL": (0.27, 0.43, 0.29, 0.37),
    "TR": (0.57, 0.73, 0.29, 0.37),
    "R": (0.77, 0.90, 0.51, 0.60),
    "BR": (0.57, 0.75, 0.79, 0.88),
    "BL": (0.27, 0.43, 0.79, 0.88),
    "L": (0.10, 0.27, 0.50, 0.68),
}
SEAT_ANCHORS = {
    "TL": (0.35, 0.27),
    "TR": (0.65, 0.27),
    "R": (0.845, 0.53),
    "BR": (0.66, 0.75),
    "BL": (0.35, 0.74),
    "L": (0.20, 0.55),
}
TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "templates", "dealer_button_letter.png")

# Wider areas around each player where the small D disc can appear.
DEALER_SEARCH_ZONES = {
    "TL": (0.25, 0.46, 0.14, 0.44),
    "TR": (0.54, 0.76, 0.14, 0.44),
    "R": (0.74, 0.93, 0.38, 0.68),
    "BR": (0.58, 0.76, 0.58, 0.90),
    "BL": (0.25, 0.46, 0.58, 0.90),
    "L": (0.10, 0.28, 0.38, 0.70),
}

ACTION_KEYWORDS = ("小盲", "大盲", "跟注", "過牌", "下注", "加注", "棄牌", "ALLIN", "ALL IN")
ACTION_LABELS = ("跟注", "過牌", "下注", "加注", "棄牌", "ALLIN", "ALL IN")


@dataclass
class SeatState:
    seat: str
    occupied: bool = False
    stack: Optional[float] = None
    folded: bool = False
    label: str = ""
    position: Optional[str] = None
    is_hero: bool = False


@dataclass
class TablePositions:
    seats: Dict[str, SeatState]
    dealer_seat: Optional[str] = None
    sb_seat: Optional[str] = None
    bb_seat: Optional[str] = None
    my_position: Optional[str] = None
    preflop_order: List[str] = field(default_factory=list)
    postflop_order: List[str] = field(default_factory=list)
    late_ratio: Optional[float] = None  # postflop 0 = first to act, 1 = last to act
    late_ratio_preflop: Optional[float] = None
    late_ratio_postflop: Optional[float] = None
    live_opponents: int = 5
    live_players: int = 6
    effective_stack: Optional[float] = None
    dealer_icon: Optional[Tuple[float, float, float]] = None  # nx, ny, score
    dealer_icon_seat: Optional[str] = None
    sb_label_seat: Optional[str] = None
    bb_label_seat: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    def stacks(self) -> Dict[str, Optional[float]]:
        return {s.seat: s.stack for s in self.seats.values()}

    def refresh_live_state(self, hero_seat: str = HERO_SEAT) -> None:
        """Recompute derived live counts/orders after folded flags change.

        ``read_table_positions`` computes these from the folds visible in one
        frame, but folds often happen between our turns.  The bot merges the
        per-frame history snapshot into a positions object and then calls this
        so the AI context sees the real number of live opponents and a
        current-street action order.
        """
        live = [
            seat
            for seat in SEAT_ORDER
            if self.seats.get(seat)
            and self.seats[seat].occupied
            and not self.seats[seat].folded
        ]
        self.live_players = len(live)
        self.live_opponents = max(0, self.live_players - 1)

        preflop_order: List[str] = []
        postflop_order: List[str] = []
        if self.bb_seat:
            start = SEAT_ORDER[(SEAT_ORDER.index(self.bb_seat) + 1) % len(SEAT_ORDER)]
            preflop_order = [s for s in _rotate(SEAT_ORDER, start) if s in live]
        else:
            preflop_order = [s for s in self.preflop_order if s in live]
        if self.sb_seat:
            postflop_order = [s for s in _rotate(SEAT_ORDER, self.sb_seat) if s in live]
        else:
            postflop_order = [s for s in self.postflop_order if s in live]
        self.preflop_order = preflop_order
        self.postflop_order = postflop_order

        self.late_ratio = None
        if postflop_order and hero_seat in postflop_order:
            idx = postflop_order.index(hero_seat)
            self.late_ratio = idx / max(1, len(postflop_order) - 1)
        elif postflop_order:
            self.late_ratio = 0.0
        self.late_ratio_postflop = self.late_ratio

        self.late_ratio_preflop = None
        if preflop_order and hero_seat in preflop_order:
            idx = preflop_order.index(hero_seat)
            self.late_ratio_preflop = idx / max(1, len(preflop_order) - 1)
        elif preflop_order:
            self.late_ratio_preflop = 0.0

        hero = self.seats.get(hero_seat)
        my_stack = hero.stack if hero is not None else None
        opp_stacks = [
            self.seats[s].stack
            for s in live
            if s != hero_seat and self.seats[s].stack is not None
        ]
        if my_stack is not None and opp_stacks:
            self.effective_stack = min(my_stack, max(opp_stacks))
        elif my_stack is not None:
            self.effective_stack = 0.0
        else:
            self.effective_stack = None

    def summary(self) -> str:
        parts = []
        for seat in SEAT_ORDER:
            st = self.seats.get(seat)
            if st is None or not st.occupied:
                continue
            pos = st.position or "?"
            stack = "?" if st.stack is None else f"{st.stack:,.0f}"
            flag = "F" if st.folded else ""
            hero = "*" if st.is_hero else ""
            parts.append(f"{seat}{hero}:{pos}:{stack}{flag}")
        return " ".join(parts)


def _in_zone(it: TextItem, zone, width: int, height: int) -> bool:
    zx0, zx1, zy0, zy1 = zone
    return zx0 * width <= it.cx <= zx1 * width and zy0 * height <= it.cy <= zy1 * height


def _zone_seat(item: TextItem, width: int, height: int) -> Optional[str]:
    for seat in SEAT_ORDER:
        if _in_zone(item, LABEL_ZONES[seat], width, height):
            return seat
    return None


def read_seat_snapshot(
    items: Sequence[TextItem], width: int, height: int
) -> Tuple[Dict[str, str], Dict[str, float]]:
    """Read the latest action label and stack visible at each seat.

    This is intentionally lighter than ``read_table_positions``: it performs no
    dealer-icon template matching and no high-resolution OCR, so the automation
    loop can call it on every frame for the hand-history recorder.  Position
    labels such as 小盲/大盲 are not actions and are ignored.
    """
    labels: Dict[str, str] = {}
    stacks: Dict[str, float] = {}
    for it in items:
        if it.cy > 0.84 * height:
            continue
        t = compact(it.text)
        if not t:
            continue
        for seat, zone in STACK_ZONES.items():
            if _in_zone(it, zone, width, height):
                v = amount_only(it.text)
                if v is not None and (seat not in stacks or v > stacks[seat]):
                    stacks[seat] = float(v)
                break
        seat = _zone_seat(it, width, height)
        if seat is None:
            continue
        if any(k in t for k in ACTION_LABELS):
            labels[seat] = t
    return labels, stacks


def _seat_for_point(nx: float, ny: float) -> Optional[str]:
    for seat in SEAT_ORDER:
        zx0, zx1, zy0, zy1 = LABEL_ZONES[seat]
        if zx0 <= nx <= zx1 and zy0 <= ny <= zy1:
            return seat
    best = None
    for seat in SEAT_ORDER:
        ax, ay = SEAT_ANCHORS[seat]
        d = (nx - ax) ** 2 + (ny - ay) ** 2
        if best is None or d < best[0]:
            best = (d, seat)
    return best[1] if best else None


def _rotate(order: Sequence[str], start: str) -> List[str]:
    idx = order.index(start)
    return list(order[idx:]) + list(order[:idx])


def find_dealer_icon(frame: np.ndarray, width: int, height: int):
    """Find the small white/dark-blue D disc near the button player.

    The disc is rendered at a slightly different scale at different seats, so
    we match the tight 20x20 letter crop over a small scale pyramid.  This is
    far more specific than looking for any white blob with blue on it (which
    also matches player avatars and portraits).
    """
    tpl = cv2.imread(TEMPLATE_PATH)
    if tpl is None:
        return None
    base_scale = width / 1324.0
    x0, y0 = int(0.04 * width), int(0.12 * height)
    x1, y1 = int(0.96 * width), int(0.91 * height)
    if x1 - x0 <= 4 or y1 - y0 <= 4:
        return None
    roi = frame[y0:y1, x0:x1]
    best = None
    for rel in (0.62, 0.68, 0.74, 0.80, 0.86, 0.92, 0.98, 1.04):
        t = cv2.resize(
            tpl,
            (max(4, int(round(tpl.shape[1] * base_scale * rel))),
             max(4, int(round(tpl.shape[0] * base_scale * rel)))),
            interpolation=cv2.INTER_AREA,
        )
        if t.shape[0] >= roi.shape[0] or t.shape[1] >= roi.shape[1]:
            continue
        res = cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if best is None or max_val > best[0]:
            cx = x0 + max_loc[0] + t.shape[1] / 2.0
            cy = y0 + max_loc[1] + t.shape[0] / 2.0
            best = (float(max_val), cx, cy)
    if best is None or best[0] < 0.58:
        if best is not None:
            # still return the location for diagnostics; caller thresholds
            return best[1] / width, best[2] / height, best[0]
        return None
    return best[1] / width, best[2] / height, best[0]


def read_table_positions(
    frame: np.ndarray,
    items: Sequence[TextItem],
    width: int,
    height: int,
    hero_seat: str = HERO_SEAT,
    previous: Optional[TablePositions] = None,
) -> TablePositions:
    seats = {s: SeatState(seat=s, is_hero=(s == hero_seat)) for s in SEAT_ORDER}
    notes: List[str] = []

    # ------------------------------------------------------------ stack labels
    for seat, zone in STACK_ZONES.items():
        vals = []
        for it in items:
            if not _in_zone(it, zone, width, height):
                continue
            v = amount_only(it.text)
            if v is not None:
                vals.append((it.confidence, v))
        if vals:
            # the stack label is the dominant amount in that region
            vals.sort(key=lambda x: x[1], reverse=True)
            seats[seat].stack = float(vals[0][1])
            seats[seat].occupied = True

    # ---------------------------------------------- SB / BB / action labels
    sb_items: List[Tuple[float, str]] = []
    bb_items: List[Tuple[float, str]] = []
    folded_seats = set()
    label_seats = set()
    for it in items:
        t = compact(it.text)
        if not t:
            continue
        if it.cy > 0.84 * height:
            continue  # bottom action bar / prompts are not seat labels
        seat = _zone_seat(it, width, height)
        if seat is None:
            continue
        if any(k in t for k in ACTION_KEYWORDS):
            label_seats.add(seat)
            seats[seat].occupied = True
            if "棄牌" in t:
                folded_seats.add(seat)
                seats[seat].folded = True
            if not seats[seat].label:
                seats[seat].label = t
        if "小盲" in t:
            sb_items.append((it.confidence, seat))
        elif "大盲" in t:
            bb_items.append((it.confidence, seat))

    # ------------------------------------------------------- dealer button D
    icon = find_dealer_icon(frame, width, height)
    icon_seat = None
    if icon is not None:
        nx, ny, score = icon
        if score >= 0.62:
            icon_seat = _seat_for_point(nx, ny)
            if icon_seat:
                seats[icon_seat].occupied = True
        else:
            notes.append(f"dealer icon score low {score:.2f}")
    # OCR fallback for the tiny D letter
    if icon_seat is None:
        for it in items:
            if compact(it.text).upper() == "D" and it.cy < 0.84 * height:
                s = _zone_seat(it, width, height)
                if s:
                    icon_seat = s
                    seats[s].occupied = True
                    break

    sb_label = max(sb_items, key=lambda x: x[0])[1] if sb_items else None
    bb_label = max(bb_items, key=lambda x: x[0])[1] if bb_items else None
    if sb_label:
        seats[sb_label].occupied = True
    if bb_label:
        seats[bb_label].occupied = True

    occupied = {s for s in SEAT_ORDER if seats[s].occupied}
    # the hero is always in a seat while we are at the table
    occupied.add(hero_seat)
    seats[hero_seat].occupied = True

    # Merge with the table state seen earlier in the same hand.  A seat is
    # never vacated inside a hand and folded players stay folded, so this
    # protects against single-frame OCR misses while cards/timers redraw.
    if previous is not None:
        for seat in SEAT_ORDER:
            prev = previous.seats.get(seat)
            if prev is None:
                continue
            if prev.occupied and not seats[seat].occupied:
                seats[seat].occupied = True
                occupied.add(seat)
            if prev.folded:
                seats[seat].folded = True
            if seats[seat].stack is None and prev.stack is not None:
                seats[seat].stack = prev.stack
            if not seats[seat].label and prev.label:
                seats[seat].label = prev.label
        # Freeze the set of players that were dealt into this hand.  A new
        # player may sit down mid-hand; they must not shift our position or
        # change the number of live opponents for the current hand.
        frozen_occupied = {
            seat for seat in SEAT_ORDER
            if previous.seats.get(seat) and previous.seats[seat].occupied
        }
        # A blind label or the dealer disc is proof this seat belongs to the
        # current hand even if it was missed on an earlier OCR frame.  A new
        # player sitting down mid-hand has none of these, so they remain
        # excluded from the frozen lineup.
        evidence = set()
        if sb_label:
            evidence.add(sb_label)
        if bb_label:
            evidence.add(bb_label)
        if icon_seat:
            evidence.add(icon_seat)
        for seat in evidence:
            if seats[seat].occupied:
                frozen_occupied.add(seat)
        frozen_occupied.add(hero_seat)
        for seat in SEAT_ORDER:
            if seat not in frozen_occupied:
                seats[seat].occupied = False
        occupied = frozen_occupied
        seats[hero_seat].occupied = True

    # ---------------------------------------------------------- dealer seat
    dealer = None
    if previous is not None and previous.dealer_seat in occupied:
        dealer = previous.dealer_seat
        if previous.dealer_icon:
            icon = previous.dealer_icon
        if previous.dealer_icon_seat:
            icon_seat = previous.dealer_icon_seat
        if icon_seat and icon_seat != dealer:
            notes.append(f"cached dealer {dealer} (icon suggested {icon_seat})")
    if previous is None or dealer not in occupied:
        if sb_label and sb_label in occupied:
            # D is the occupied seat immediately before SB clockwise
            order = _rotate(SEAT_ORDER, sb_label)
            prev = None
            for s in reversed(order[1:]):
                if s in occupied:
                    prev = s
                    break
            dealer = prev
        elif icon_seat and icon_seat in occupied:
            dealer = icon_seat
        elif bb_label and bb_label in occupied:
            # previous occupied before BB is SB, the one before that is D
            order = _rotate(SEAT_ORDER, bb_label)
            prev = [s for s in reversed(order[1:]) if s in occupied]
            if len(prev) >= 2:
                dealer = prev[1]
    if dealer is None and icon_seat:
        dealer = icon_seat
        notes.append("dealer inferred from icon only")

    sb_derived = None
    bb_derived = None
    # if we still have no dealer, nothing else can be derived reliably
    if dealer is not None:
        occupied_order = _rotate(SEAT_ORDER, dealer)
        occ_after = [s for s in occupied_order if s in occupied and s != dealer]
        sb = occ_after[0] if len(occ_after) >= 1 else None
        bb = occ_after[1] if len(occ_after) >= 2 else None
        sb_derived, bb_derived = sb, bb
        seats[dealer].position = "BTN"
        if sb:
            seats[sb].position = "SB"
        if bb:
            seats[bb].position = "BB"
        rest = occ_after[2:]
        label_map = {3: ["UTG", "HJ", "CO"], 2: ["UTG", "CO"], 1: ["CO"], 0: []}
        for s, pos in zip(rest, label_map.get(len(rest), [])):
            seats[s].position = pos
        if sb_label and sb_label != sb:
            notes.append(f"SB label {sb_label} != derived {sb}")
        if bb_label and bb_label != bb:
            notes.append(f"BB label {bb_label} != derived {bb}")
        if icon_seat and icon_seat != dealer:
            notes.append(f"D icon {icon_seat} != derived {dealer}")
    else:
        notes.append("dealer seat unknown: positions not assigned")

    # ------------------------------------------------------------ live sets
    live = [s for s in occupied if not seats[s].folded]
    # the hero is never folded while we are asked to act, but keep it safe
    live_players = len(live)
    live_opponents = max(0, live_players - 1)

    # ------------------------------------------------------- action orders
    preflop_order: List[str] = []
    postflop_order: List[str] = []
    if dealer is not None:
        occ_order = _rotate(SEAT_ORDER, dealer)
        occ_after = [s for s in occ_order if s in occupied and s != dealer]
        sb = occ_after[0] if occ_after else None
        bb = occ_after[1] if len(occ_after) > 1 else None
        if bb:
            start = SEAT_ORDER[(SEAT_ORDER.index(bb) + 1) % len(SEAT_ORDER)]
            preflop_order = [s for s in _rotate(SEAT_ORDER, start) if s in live]
        if sb:
            postflop_order = [s for s in _rotate(SEAT_ORDER, sb) if s in live]

    # late_ratio for the postflop / preflop action order (0 = first, 1 = last)
    late_ratio = None
    if postflop_order and hero_seat in postflop_order:
        idx = postflop_order.index(hero_seat)
        late_ratio = idx / max(1, len(postflop_order) - 1)
    elif postflop_order:
        late_ratio = 0.0
    late_ratio_preflop = None
    if preflop_order and hero_seat in preflop_order:
        idx = preflop_order.index(hero_seat)
        late_ratio_preflop = idx / max(1, len(preflop_order) - 1)
    elif preflop_order:
        late_ratio_preflop = 0.0

    # stack depth: effective stack is hero vs the largest live opponent stack
    my_stack = seats[hero_seat].stack
    opp_stacks = [seats[s].stack for s in live if s != hero_seat and seats[s].stack is not None]
    effective = None
    if my_stack is not None and opp_stacks:
        effective = min(my_stack, max(opp_stacks))
    elif my_stack is not None:
        effective = 0.0

    return TablePositions(
        seats=seats,
        dealer_seat=dealer,
        sb_seat=sb_derived,
        bb_seat=bb_derived,
        my_position=seats[hero_seat].position,
        preflop_order=preflop_order,
        postflop_order=postflop_order,
        late_ratio=late_ratio,
        late_ratio_preflop=late_ratio_preflop,
        late_ratio_postflop=late_ratio,
        live_opponents=live_opponents,
        live_players=live_players,
        effective_stack=effective,
        dealer_icon=icon,
        dealer_icon_seat=icon_seat,
        sb_label_seat=sb_label,
        bb_label_seat=bb_label,
        notes=notes,
    )
