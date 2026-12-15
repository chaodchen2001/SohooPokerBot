"""Parsing of game screens into structured UI information."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .ocr import TextItem, amount_only, compact, joined_text, parse_amount_text

BOTTOM_Y = 0.86
POT_ZONE = (0.43, 0.59, 0.36, 0.45)  # x0 x1 y0 y1
BET_BAND = (0.25, 0.80, 0.37, 0.68)
PREFLOP_STACK_ZONES = [
    (0.27, 0.43, 0.29, 0.37),
    (0.57, 0.73, 0.29, 0.37),
    (0.77, 0.90, 0.51, 0.60),
    (0.57, 0.75, 0.79, 0.88),
    (0.27, 0.43, 0.79, 0.88),
    (0.10, 0.27, 0.50, 0.68),
]

STATE_LOBBY = "lobby"
STATE_LEVEL = "level_dialog"
STATE_GAME = "in_game"
STATE_WAITING = "waiting"
STATE_SEAT = "seat_prompt"
STATE_BACK = "back_menu"
STATE_LEAVE = "leave_confirm"
STATE_BET = "bet_panel"
STATE_CHAT = "chat_panel"
STATE_EMOTE = "emote_panel"
STATE_CONFIRM = "confirm_dialog"
STATE_PROFILE = "profile_panel"
STATE_UNKNOWN = "unknown"


@dataclass
class ActionBar:
    fold: Optional[TextItem]
    call: Optional[TextItem]
    call_kind: Optional[str]  # call | check | call_allin
    call_amount: Optional[float]
    raise_btn: Optional[TextItem]
    raise_is_allin: bool
    bottom_text: str

    def signature(self) -> Tuple:
        def key(item):
            return (compact(item.text), round(item.cx), round(item.cy)) if item else None
        return (self.call_kind, self.call_amount, key(self.fold), key(self.call), key(self.raise_btn), self.raise_is_allin)


@dataclass
class BetPanelInfo:
    confirm: Optional[TextItem]
    presets: Dict[str, TextItem] = field(default_factory=dict)
    enabled: Dict[str, bool] = field(default_factory=dict)
    target_text: Optional[TextItem] = None
    header_text: Optional[TextItem] = None
    target_amount: Optional[float] = None
    max_amount: Optional[float] = None

    def best_preset(self, wanted: Optional[str]) -> Optional[TextItem]:
        """Return the desired preset, or the nearest *enabled* fallback."""
        order = ["2倍底池", "全底池", "1/2底池", "ALL IN"]
        start = 0
        if wanted in order:
            start = order.index(wanted)
        for name in order[start:]:
            if name in self.presets and self.enabled.get(name, True):
                return self.presets[name]
        # if the desired one is disabled, try anything enabled
        for name in order:
            if name in self.presets and self.enabled.get(name, True):
                return self.presets[name]
        return None


def contains(text: str, needles: Sequence[str]) -> bool:
    return any(n in text for n in needles)


def classify(items: Sequence[TextItem], width: int, height: int) -> str:
    text = "".join(compact(it.text) for it in items)
    # Overlays first
    if "離開常規桌" in text or ("繼續遊戲" in text and "返回大廳" in text):
        return STATE_LEAVE
    if "聊天記錄" in text or ("上頭了" in text and "祝好運" in text):
        return STATE_CHAT
    if "TA的財富" in text or "印象標簽" in text or ("遊戲統計" in text and "收集&豪車" in text):
        return STATE_PROFILE
    if "活力秀" in text or ("表情" in text and any(e in text for e in ("生氣", "挑釁", "高興", "沮喪"))):
        return STATE_EMOTE
    if ("確認" in text or "確定" in text) and contains(text, ("1/2底池", "全底池", "2倍底池", "加注到", "下注到")):
        return STATE_BET
    if ("確認" in text or "確定" in text) and ("取消" in text) and "加入" not in text:
        return STATE_CONFIRM
    # A seat prompt/empty table can contain "盲注", "開始" and "遊戲" in
    # "請等待下一局開始 ... 立即加入遊戲"; it must not be mistaken for the
    # level dialog.  The real level dialog has the 開始遊戲 button or a
    # 最小/最大 買入 label.
    if "立即加入遊戲" in text or "點擊座位按鈕" in text:
        return STATE_SEAT
    if "開始遊戲" in text or ("最小" in text and "最大" in text and "買入" in text):
        return STATE_LEVEL
    if "返回大廳" in text and contains(text, ("切換牌桌", "規則說明", "短語語音")):
        return STATE_BACK
    if "選擇牌桌" in text:
        return STATE_LOBBY
    if "請等待下一局" in text:
        return STATE_WAITING
    if contains(text, ("NO LIMIT", "HOLD'EM", "棄牌", "跟注", "過牌", "下注", "加注", "小盲", "大盲", "ALLIN", "跟任意注", "高牌", "一對", "兩對", "三條", "順子", "同花", "葫蘆", "四條", "同花順")):
        return STATE_GAME
    return STATE_UNKNOWN


def _cx_cy(item: TextItem):
    return item.cx, item.cy


def parse_action_bar(items: Sequence[TextItem], width: int, height: int) -> Optional[ActionBar]:
    bottom = [
        it for it in items
        if it.cy > BOTTOM_Y * height and it.cy < 0.99 * height and it.cx > 0.20 * width
    ]
    if not bottom:
        return None
    bottom_text = joined_text(bottom)
    quick = ("跟任意注", "過牌/棄牌", "過牌／棄牌", "任意注")
    if any(q in compact(it.text) for it in bottom for q in quick):
        return None
    if contains(bottom_text, ("請等待", "點擊座位", "立即加入")):
        return None
    # action labels only
    labels = ("棄牌", "跟注", "過牌", "下注", "加注", "ALLIN")
    action_items = []
    for it in bottom:
        t = compact(it.text)
        if "任意注" in t:
            continue
        if any(lbl in t for lbl in labels):
            action_items.append(it)
    if not action_items:
        return None
    action_items.sort(key=lambda it: it.cx)
    fold = next((it for it in action_items if "棄牌" in compact(it.text)), None)
    if fold is None:
        # A real action bar always offers fold.  A lone "ALLIN"/winner banner
        # at showdown is not an actionable turn.
        return None
    nonfold = [it for it in action_items if it is not fold]
    if not nonfold:
        if fold is None:
            return None
        # Defensive: some all-in situations only leave the fold button usable.
        return ActionBar(
            fold=fold,
            call=None,
            call_kind=None,
            call_amount=None,
            raise_btn=None,
            raise_is_allin=False,
            bottom_text=bottom_text,
        )
    call_item = nonfold[0]
    raise_item = nonfold[-1] if len(nonfold) >= 2 else None
    ctext = compact(call_item.text)
    if "跟注" in ctext:
        call_kind = "call"
    elif "過牌" in ctext:
        call_kind = "check"
    elif "ALLIN" in ctext:
        call_kind = "call_allin"
    else:
        # The first remaining button is a bet/raise; the call button must be
        # missing from OCR.  Treat it as not-yet-actionable so the next frame
        # can be read again instead of clicking the wrong thing.
        return None
    call_amount: Optional[float]
    if call_kind == "check":
        call_amount = 0.0
    else:
        call_amount = parse_amount_text(call_item.text)
        if call_amount is None:
            # amount may have been OCR'd as a nearby separate item
            near = [
                it for it in bottom
                if abs(it.cy - call_item.cy) < 22
                and it.cx >= call_item.x0 - 10
                and it.cx <= call_item.x1 + 160
                and it is not call_item
            ]
            for it in sorted(near, key=lambda x: x.cx):
                v = amount_only(it.text)
                if v is not None:
                    call_amount = v
                    break
            if call_amount is None:
                combined = "".join(compact(it.text) for it in sorted(near + [call_item], key=lambda x: x.cx))
                call_amount = parse_amount_text(combined)
    raise_is_allin = bool(raise_item and "ALLIN" in compact(raise_item.text))
    return ActionBar(
        fold=fold,
        call=call_item,
        call_kind=call_kind,
        call_amount=call_amount,
        raise_btn=raise_item,
        raise_is_allin=raise_is_allin,
        bottom_text=bottom_text,
    )


def parse_bet_panel(items: Sequence[TextItem], width: int, height: int, frame=None) -> BetPanelInfo:
    confirm = None
    presets: Dict[str, TextItem] = {}
    enabled: Dict[str, bool] = {}
    header = None
    target_amount = None
    max_amount = None
    for it in items:
        t = compact(it.text)
        if ("確認" in t or "確定" in t) and (it.cx > 0.5 * width or confirm is None):
            if confirm is None or it.cx > confirm.cx:
                confirm = it
        if "加注到" in t or "下注到" in t:
            header = it
        label = None
        if "底池" in t:
            if "倍" in t and "2" in t:
                label = "2倍底池"
            elif "全" in t:
                label = "全底池"
            elif "1/2" in t or "1／2" in t or "半" in t:
                label = "1/2底池"
        elif "ALLIN" in t:
            label = "ALL IN"
        if label:
            if label not in presets or it.confidence > presets[label].confidence:
                presets[label] = it
    if frame is not None:
        for label, item in presets.items():
            enabled[label] = _text_is_bright(frame, item)
    else:
        for label in presets:
            enabled[label] = True
    # The big "下注到 / 加注到" number directly below the header.
    if header is not None:
        # header may itself contain the amount (OCR sometimes groups them)
        embedded = parse_amount_text(header.text)
        if embedded and embedded > 0:
            target_amount = embedded
        best = None
        for it in items:
            if it is header:
                continue
            if it.cy <= header.cy:
                continue
            if it.cy > header.cy + 0.20 * height:
                continue
            v = amount_only(it.text)
            if v is None:
                continue
            dist = abs(it.cx - header.cx) + 1.5 * abs(it.cy - header.cy)
            if best is None or dist < best[0]:
                best = (dist, v, it)
        if best is not None:
            target_amount = best[1]
    # Maximum all-in amount displayed at the top of the slider (right side).
    others = []
    for it in items:
        if it.cx > 0.84 * width and 0.15 * height < it.cy < 0.36 * height:
            v = amount_only(it.text)
            if v is not None:
                others.append(v)
    if others:
        max_amount = max(others)
    target_text = best[2] if header is not None and best is not None else None
    return BetPanelInfo(
        confirm=confirm,
        presets=presets,
        enabled=enabled,
        target_text=target_text,
        header_text=header,
        target_amount=target_amount,
        max_amount=max_amount,
    )


_BLIND_FRACTION_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KMB]?)\s*/\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KMB]?)", re.IGNORECASE)


def parse_blind(items: Sequence[TextItem], width: int, height: int) -> Optional[Tuple[float, float, str]]:
    label = next((it for it in items if "盲注" in compact(it.text)), None)
    cands = []
    for it in items:
        t = compact(it.text)
        if "/" not in t:
            continue
        if it.cx > 0.5 * width:
            continue
        if not _BLIND_FRACTION_RE.search(t):
            continue
        d = abs(it.cy - label.cy) if label is not None else it.cy
        cands.append((d, it))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    it = cands[0][1]
    m = _BLIND_FRACTION_RE.search(compact(it.text))
    if not m:
        return None

    def val(num, unit):
        v = float(num.replace(",", ""))
        unit = (unit or "").upper()
        return v * {"K": 1e3, "M": 1e6, "B": 1e9, "": 1}[unit]

    return val(m.group(1), m.group(2)), val(m.group(3), m.group(4)), it.text


def parse_buyin_range(
    items: Sequence[TextItem], width: int, height: int
) -> Optional[Tuple[float, float, str]]:
    """Read the selected table's minimum/maximum buy-in from the level dialog."""
    label = next(
        (
            it
            for it in items
            if "最小" in compact(it.text)
            and "最大" in compact(it.text)
            and "買入" in compact(it.text)
        ),
        None,
    )
    if label is None:
        return None
    candidates = []
    for it in items:
        t = compact(it.text)
        if "/" not in t or it.cx <= 0.5 * width:
            continue
        if not _BLIND_FRACTION_RE.search(t):
            continue
        d = abs(it.cy - label.cy) if label is not None else it.cy
        candidates.append((d, it))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    it = candidates[0][1]
    m = _BLIND_FRACTION_RE.search(compact(it.text))
    if not m:
        return None

    def val(num, unit):
        v = float(num.replace(",", ""))
        unit = (unit or "").upper()
        return v * {"K": 1e3, "M": 1e6, "B": 1e9, "": 1}[unit]

    return val(m.group(1), m.group(2)), val(m.group(3), m.group(4)), it.text


def in_zone(it: TextItem, zone, width: int, height: int) -> bool:
    x0, x1, y0, y1 = zone
    return x0 * width <= it.cx <= x1 * width and y0 * height <= it.cy <= y1 * height


def _current_bets(items: Sequence[TextItem], width: int, height: int) -> float:
    """Sum the chips currently committed on the table (not the stack labels)."""
    total = 0.0
    for it in items:
        if not in_zone(it, BET_BAND, width, height):
            continue
        if in_zone(it, POT_ZONE, width, height):
            continue
        if any(in_zone(it, z, width, height) for z in PREFLOP_STACK_ZONES):
            continue
        v = amount_only(it.text)
        # Card ranks are also OCR'd as bare numbers (5, 10, ...) inside the
        # table area.  Real chips in this game are in the thousands.
        if v is not None and v >= 1000:
            total += v
    return total


def parse_pot(items: Sequence[TextItem], board_count: int, width: int, height: int) -> Optional[float]:
    if board_count >= 3:
        # Postflop the banner above the board is the pot carried in from
        # earlier streets.  The chips committed on the current street remain
        # shown beside the players and must be added; otherwise a large
        # current bet appears to be an impossible overbet and pot odds are
        # badly underestimated.
        display = None
        for it in items:
            if not in_zone(it, POT_ZONE, width, height):
                continue
            v = amount_only(it.text)
            if v is not None and (display is None or v > display):
                display = v
        bets = _current_bets(items, width, height)
        total = (float(display) if display is not None else 0.0) + bets
        if display is None and bets <= 0:
            return None
        return total
    # Preflop: no carried pot; all visible chips are the current pot.
    total = _current_bets(items, width, height)
    return total if total > 0 else None


def count_folded(items: Sequence[TextItem], width: int, height: int) -> int:
    n = 0
    for it in items:
        if it.cy < BOTTOM_Y * height and "棄牌" in compact(it.text):
            n += 1
    return n


def action_bar_is_active(frame: np.ndarray) -> bool:
    """Detect whether the coloured action buttons belong to us.

    This game renders the current actor's buttons in saturated red/green/orange
    even when that actor is somebody else; during another player's turn the
    bottom bar is the same shape but purple/blue.  The green vertical highlight
    on the active avatar is a second cue, but the bottom button colours are the
    most reliable frame-level signal.
    """
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    roi = hsv[int(0.86 * h): int(0.98 * h), int(0.25 * w): int(0.99 * w)]
    if roi.size == 0:
        return False
    H, S, V = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    red = (((H < 15) | (H > 170)) & (S > 100) & (V > 80)).mean()
    green = (((H > 35) & (H < 90)) & (S > 80) & (V > 80)).mean()
    blue = (((H >= 90) & (H <= 140)) & (S > 80) & (V > 60)).mean()
    # Our active bar has a red fold button plus green/orange buttons.  The
    # inactive bar is uniformly purple/blue.  Do not require the green call
    # button: facing an all-in the UI can offer only a fold button.
    return bool(red > 0.04 and blue < 0.20)


def _text_is_bright(frame: np.ndarray, item: TextItem) -> bool:
    h, w = frame.shape[:2]
    x0, y0 = max(0, int(item.x0)), max(0, int(item.y0))
    x1, y1 = min(w, int(item.x1)), min(h, int(item.y1))
    crop = frame[y0:y1, x0:x1]
    if crop.size == 0:
        return True
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    bright = ((hsv[:, :, 2] > 200) & (hsv[:, :, 1] < 90)).mean()
    return bool(bright > 0.08)


def find_red_button_center(frame: np.ndarray):
    """Locate the large red fold button in the active action bar."""
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    y0, y1 = int(0.86 * h), int(0.99 * h)
    x0, x1 = int(0.25 * w), int(0.99 * w)
    roi = hsv[y0:y1, x0:x1]
    if roi.size == 0:
        return None
    H, S, V = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    red = (((H < 15) | (H > 170)) & (S > 110) & (V > 80)).astype(np.uint8) * 255
    n, _, stats, cents = cv2.connectedComponentsWithStats(red, 8)
    best = None
    for i in range(1, n):
        xx, yy, ww, hh, area = stats[i]
        if area < 800:
            continue
        if ww < 40 or hh < 18:
            continue
        cand = (area, float(cents[i][0]), float(cents[i][1]))
        if best is None or cand[0] > best[0]:
            best = cand
    if best is None:
        return None
    cx = (x0 + best[1]) / w
    cy = (y0 + best[2]) / h
    return cx, cy
