"""Per-hand action history and hero bankroll curve for the Sohoo bot.

The game UI only shows each seat's latest action, so the recorder observes the
table on every automation frame and turns those observations into an ordered
action list.  It also writes a machine-readable hands CSV, an actions CSV and a
human/LLM-friendly Markdown review report.

Data files are written under ``logs`` by default:

* ``history_<timestamp>_hands.csv``   -- one row per completed hand
* ``history_<timestamp>_actions.csv`` -- one row per observed player action
* ``history_<timestamp>.md``          -- readable report and bankroll curve
"""
from __future__ import annotations

import csv
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .positions import HERO_SEAT, SEAT_ORDER, TablePositions

LOG = logging.getLogger("sohoo.history")

STREETS = ("preflop", "flop", "turn", "river")
STREET_BY_BOARD = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}
BETTING_ACTIONS = {"call", "bet", "raise", "allin"}
CHECK_FOLD = {"check", "fold"}

HANDS_FIELDS = [
    "hand",
    "started_at",
    "ended_at",
    "big_blind",
    "buy_in",
    "hero_position",
    "hero_cards",
    "board",
    "hero_stack_start",
    "hero_stack_end",
    "hero_net",
    "cumulative_net",
    "hero_result",
    "final_pot",
    "action_count",
    "positions",
]
ACTION_FIELDS = [
    "hand",
    "seq",
    "street",
    "detected_at",
    "seat",
    "position",
    "is_hero",
    "action",
    "raw_action",
    "amount",
    "stack_after",
    "pot_after",
    "board",
    "hero_cards",
]


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _card_text(card: Any) -> str:
    acpc = getattr(card, "acpc", None)
    if callable(acpc):
        try:
            return str(acpc())
        except Exception:
            pass
    return str(card)


def _cards_text(cards: Optional[Sequence[Any]]) -> str:
    if not cards:
        return ""
    return " ".join(_card_text(c) for c in cards)


def _fmt(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{value:.0f}"


def _fmt_h(value: Optional[float]) -> str:
    if value is None:
        return "?"
    return f"{value:,.0f}"


def _sparkline(values: Sequence[float]) -> str:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return ""
    if len(vals) == 1:
        return "●"
    chars = "▁▂▃▄▅▆▇█"
    lo, hi = min(vals), max(vals)
    if hi - lo <= 0:
        return "▄" * len(vals)
    return "".join(chars[int(round((v - lo) / (hi - lo) * (len(chars) - 1)))] for v in vals)


def normalize_action(raw: Optional[str]) -> Optional[str]:
    """Map the game's action label (Chinese/ALLIN) to a stable CSV value."""
    if not raw:
        return None
    t = "".join(str(raw).split())
    aliases = (
        ("跟注", "call"),
        ("加注", "raise"),
        ("下注", "bet"),
        ("過牌", "check"),
        ("过牌", "check"),
        ("棄牌", "fold"),
        ("弃牌", "fold"),
        ("ALLIN", "allin"),
        ("ALL IN", "allin"),
        ("全下", "allin"),
    )
    for needle, value in aliases:
        if needle in t:
            return value
    return None


@dataclass
class PlayerInfo:
    seat: str
    position: Optional[str] = None
    stack_start: Optional[float] = None
    is_hero: bool = False


@dataclass
class ActionRecord:
    hand: int
    seq: int
    street: str
    detected_at: str
    seat: str
    position: Optional[str]
    is_hero: bool
    action: str
    raw_action: str
    amount: Optional[float]
    stack_after: Optional[float]
    pot_after: Optional[float]
    board: str
    hero_cards: str


@dataclass
class HandRecord:
    number: int
    started_at: str
    big_blind: Optional[float] = None
    buy_in: Optional[float] = None
    hero_position: Optional[str] = None
    hero_cards: str = ""
    board: str = ""
    ended_at: Optional[str] = None
    players: Dict[str, PlayerInfo] = field(default_factory=dict)
    actions: List[ActionRecord] = field(default_factory=list)
    hero_stack_start: Optional[float] = None
    hero_stack_end: Optional[float] = None
    hero_net: Optional[float] = None
    cumulative_net: Optional[float] = None
    hero_result: str = "unknown"
    final_pot: Optional[float] = None
    positions_summary: str = ""
    street: str = "preflop"


@dataclass
class _SeatObservation:
    label: Optional[str] = None
    raw_label: str = ""
    stack: Optional[float] = None
    last_action: Optional[ActionRecord] = None
    stack_before_last_action: Optional[float] = None
    folded: bool = False
    allin: bool = False


class HandHistory:
    def __init__(self, output_dir: str, stem: Optional[str] = None):
        self.output_dir = os.path.abspath(output_dir)
        os.makedirs(self.output_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.stem = stem or f"history_{stamp}"
        self.hands_path = os.path.join(self.output_dir, f"{self.stem}_hands.csv")
        self.actions_path = os.path.join(self.output_dir, f"{self.stem}_actions.csv")
        self.report_path = os.path.join(self.output_dir, f"{self.stem}.md")
        self.started_at = _now_iso()
        self._hands: List[HandRecord] = []
        self._current: Optional[HandRecord] = None
        self._obs: Dict[str, _SeatObservation] = {}
        self._street_order: List[str] = []
        self._last_actor: Optional[str] = None
        self._seq = 0
        self._cumulative_net = 0.0
        self._closed = False
        self._hands_file = open(self.hands_path, "w", encoding="utf-8", newline="")
        self._actions_file = open(self.actions_path, "w", encoding="utf-8", newline="")
        self._hands_writer = csv.writer(self._hands_file)
        self._actions_writer = csv.writer(self._actions_file)
        self._hands_writer.writerow(HANDS_FIELDS)
        self._actions_writer.writerow(ACTION_FIELDS)
        self._hands_file.flush()
        self._actions_file.flush()
        self._write_report()

    # ------------------------------------------------------------------ lifecycle
    def start_hand(
        self,
        hand_number: int,
        hero_cards: Optional[Sequence[Any]] = None,
        board: Optional[Sequence[Any]] = None,
        positions: Optional[TablePositions] = None,
        buy_in: Optional[float] = None,
        big_blind: Optional[float] = None,
    ) -> None:
        if self._current is not None:
            self.end_hand(reason="new hand")
        self._seq = 0
        self._last_actor = None
        self._street_order = []
        self._obs = {}
        record = HandRecord(
            number=int(hand_number),
            started_at=_now_iso(),
            big_blind=float(big_blind) if big_blind is not None else None,
            buy_in=float(buy_in) if buy_in is not None else None,
            hero_cards=_cards_text(hero_cards),
            board=_cards_text(board),
        )
        self._current = record
        self._refresh_street_order(positions)
        if positions is not None:
            self._update_players(positions)
        if self._seq == 0:
            self._capture_initial_stacks()
        LOG.info("history: hand %d started", record.number)

    def observe(
        self,
        hand_number: int,
        board: Optional[Sequence[Any]] = None,
        labels: Optional[Dict[str, str]] = None,
        stacks: Optional[Dict[str, float]] = None,
        pot: Optional[float] = None,
        positions: Optional[TablePositions] = None,
    ) -> None:
        record = self._current
        if record is None or int(hand_number) != record.number:
            return
        labels = labels or {}
        stacks = stacks or {}
        if positions is not None:
            self._update_players(positions)
        # Positions may arrive after the first observation (e.g. dealer detection
        # needs a few frames).  It is not an action and must not be treated as one.
        self._ensure_observations(stacks, labels)
        board_cards = list(board or [])
        record.board = _cards_text(board_cards)
        if pot is not None:
            record.final_pot = float(pot)
        street = STREET_BY_BOARD.get(len(board_cards), "unknown")
        if street != record.street:
            self._enter_street(street)
        self._refresh_street_order(positions)
        if self._seq == 0:
            self._capture_initial_stacks()
        # Current stack for each seat, preferring the lightweight per-frame OCR.
        # If that OCR misses a stack, keep the last stack we observed instead of
        # falling back to a position parse that may be many frames stale (it is
        # only refreshed on our turns).
        current_stacks: Dict[str, Optional[float]] = {}
        for seat in self._obs:
            value = stacks.get(seat)
            if value is None:
                value = self._obs[seat].stack
            if value is None and positions is not None:
                st = positions.seats.get(seat)
                value = st.stack if st is not None else None
            current_stacks[seat] = float(value) if value is not None else None
        self._observe_actions(
            labels=labels,
            current_stacks=current_stacks,
            board_text=record.board,
            pot=pot,
        )
        # Keep the last known stack even when OCR misses it for this frame.
        for seat, value in current_stacks.items():
            if value is not None:
                self._obs[seat].stack = value
        if self._seq == 0:
            self._backfill_hero_position()
        if record.hero_stack_start is None:
            h = record.players.get(HERO_SEAT)
            if h is not None:
                record.hero_stack_start = h.stack_start

    def end_hand(
        self,
        board: Optional[Sequence[Any]] = None,
        positions: Optional[TablePositions] = None,
        reason: str = "hand end",
    ) -> None:
        record = self._current
        if record is None:
            return
        if positions is not None:
            self._update_players(positions)
        if board:
            record.board = _cards_text(board)
        record.ended_at = _now_iso()
        # Backfill seat positions learned after an action was observed.
        for action in record.actions:
            if not action.position:
                player = record.players.get(action.seat)
                if player is not None and player.position:
                    action.position = player.position
            if action.seat == HERO_SEAT:
                action.is_hero = True
        hero = record.players.get(HERO_SEAT)
        if record.hero_position is None:
            record.hero_position = (hero.position if hero else None) or (
                positions.my_position if positions is not None else None
            )
        if record.hero_stack_start is None and hero is not None:
            record.hero_stack_start = hero.stack_start
        hero_obs = self._obs.get(HERO_SEAT)
        if hero_obs is not None and hero_obs.stack is not None:
            record.hero_stack_end = hero_obs.stack
        elif positions is not None:
            hero_seat = positions.seats.get(HERO_SEAT)
            if hero_seat is not None and hero_seat.stack is not None:
                record.hero_stack_end = float(hero_seat.stack)
        if record.hero_stack_end is None and hero is not None:
            record.hero_stack_end = hero.stack_start
        if record.hero_stack_start is not None and record.hero_stack_end is not None:
            net = record.hero_stack_end - record.hero_stack_start
            record.hero_net = net
            self._cumulative_net += net
            record.cumulative_net = self._cumulative_net
            if net > 0.5:
                record.hero_result = "win"
            elif net < -0.5:
                record.hero_result = "loss"
            else:
                record.hero_result = "break-even"
        elif self._hands:
            record.cumulative_net = self._hands[-1].cumulative_net
        else:
            record.cumulative_net = self._cumulative_net
        if not record.positions_summary:
            record.positions_summary = self._positions_summary(record, positions)
        # Write all actions for the completed hand, then its hands.csv row.
        for action in record.actions:
            self._actions_writer.writerow(
                [
                    action.hand,
                    action.seq,
                    action.street,
                    action.detected_at,
                    action.seat,
                    action.position or "",
                    "1" if action.is_hero else "0",
                    action.action,
                    action.raw_action,
                    _fmt(action.amount),
                    _fmt(action.stack_after),
                    _fmt(action.pot_after),
                    action.board,
                    action.hero_cards,
                ]
            )
        self._actions_file.flush()
        self._hands_writer.writerow(
            [
                record.number,
                record.started_at,
                record.ended_at,
                _fmt(record.big_blind),
                _fmt(record.buy_in),
                record.hero_position or "",
                record.hero_cards,
                record.board,
                _fmt(record.hero_stack_start),
                _fmt(record.hero_stack_end),
                _fmt(record.hero_net),
                _fmt(record.cumulative_net),
                record.hero_result,
                _fmt(record.final_pot),
                len(record.actions),
                record.positions_summary,
            ]
        )
        self._hands_file.flush()
        self._hands.append(record)
        self._current = None
        self._obs = {}
        LOG.info(
            "history: hand %d ended (%s, %d actions, hero %s -> %s)",
            record.number,
            reason,
            len(record.actions),
            _fmt_h(record.hero_stack_start),
            _fmt_h(record.hero_stack_end),
        )
        self._write_report()

    def close(self) -> None:
        if self._closed:
            return
        if self._current is not None:
            self.end_hand(reason="session close")
        self._write_report(final=True)
        try:
            self._hands_file.flush()
            self._actions_file.flush()
        finally:
            self._hands_file.close()
            self._actions_file.close()
        self._closed = True

    def current_action_path(self) -> List[Dict[str, Any]]:
        """Every observed action in the current hand, in chronological order.

        The list is the full hand path (preflop through the current decision)
        and is deliberately not truncated.  When the next hand starts a new
        HandRecord is created, so this naturally forgets the previous hand.
        """
        record = self._current
        if record is None:
            return []
        return [
            {
                "seq": action.seq,
                "street": action.street,
                "seat": action.seat,
                "position": action.position,
                "is_hero": bool(action.is_hero),
                "action": action.action,
                "raw_action": action.raw_action,
                "amount": action.amount,
                "stack_after": action.stack_after,
                "pot_after": action.pot_after,
            }
            for action in record.actions
        ]

    def current_seat_state(self) -> Dict[str, Dict[str, Any]]:
        """Current per-seat state for the AI/position merge.

        Labels are current-street only (the recorder resets them on each new
        street), folded flags persist for the whole hand, and stacks are the
        latest observations.  The AI sees this instead of possibly stale
        one-frame positions.
        """
        if self._current is None:
            return {}
        return {
            seat: {
                "folded": bool(obs.folded),
                "allin": bool(obs.allin),
                "stack": obs.stack,
                "last_action": obs.raw_label or obs.label or "",
            }
            for seat, obs in self._obs.items()
        }

    def last_hero_stack(self) -> Optional[float]:
        """Hero's stack at the end of the most recently completed hand."""
        if self._hands:
            return self._hands[-1].hero_stack_end
        return None

    # ------------------------------------------------------------------ internals
    def _enter_street(self, street: str) -> None:
        record = self._current
        if record is None:
            return
        record.street = street
        self._last_actor = None
        for obs in self._obs.values():
            if obs.folded or obs.allin:
                # Folded/all-in players cannot act again this hand.  Their
                # label may persist across streets; do not treat it as a new
                # action when the board changes.
                obs.label = "fold" if obs.folded else "allin"
                obs.last_action = None
                obs.stack_before_last_action = None
                continue
            obs.label = None
            obs.raw_label = ""
            obs.last_action = None
            obs.stack_before_last_action = None

    def _refresh_street_order(self, positions: Optional[TablePositions]) -> None:
        record = self._current
        if record is None:
            return
        if positions is not None:
            if record.street == "flop" or record.street in ("turn", "river"):
                order = list(positions.postflop_order)
            else:
                order = list(positions.preflop_order)
            if order:
                self._street_order = order
                return
        if not self._street_order:
            self._street_order = list(SEAT_ORDER)

    def _update_players(self, positions: TablePositions) -> None:
        record = self._current
        if record is None:
            return
        for seat in SEAT_ORDER:
            st = positions.seats.get(seat)
            if st is None or not st.occupied:
                continue
            player = record.players.get(seat)
            if player is None:
                player = PlayerInfo(seat=seat, is_hero=bool(st.is_hero))
                record.players[seat] = player
            if st.position:
                player.position = st.position
            if st.is_hero:
                player.is_hero = True
            if player.stack_start is None and st.stack is not None and self._seq == 0:
                player.stack_start = float(st.stack)
            obs = self._obs.get(seat)
            if obs is None:
                obs = _SeatObservation(stack=float(st.stack) if st.stack is not None else None)
                self._obs[seat] = obs
            elif obs.stack is None and st.stack is not None:
                obs.stack = float(st.stack)
        if positions.my_position:
            record.hero_position = positions.my_position
        hero = record.players.get(HERO_SEAT)
        if hero is not None:
            if record.hero_position is None:
                record.hero_position = hero.position
            if record.hero_stack_start is None and hero.stack_start is not None:
                record.hero_stack_start = hero.stack_start
        if self._seq == 0:
            summary = positions.summary()
            if summary:
                record.positions_summary = summary

    def _ensure_observations(
        self, stacks: Dict[str, float], labels: Dict[str, str]
    ) -> None:
        record = self._current
        if record is None:
            return
        for seat in SEAT_ORDER:
            if seat not in self._obs:
                if seat in stacks or seat in labels:
                    self._obs[seat] = _SeatObservation(
                        stack=float(stacks[seat]) if seat in stacks else None
                    )
        for seat, stack_value in stacks.items():
            obs = self._obs.setdefault(seat, _SeatObservation())
            if obs.stack is None:
                obs.stack = float(stack_value)
            if seat not in record.players:
                record.players[seat] = PlayerInfo(seat=seat, is_hero=(seat == HERO_SEAT))
        for seat in labels:
            if seat not in record.players:
                record.players[seat] = PlayerInfo(seat=seat, is_hero=(seat == HERO_SEAT))
        # Make sure every player in positions has an observation object.
        for seat, player in record.players.items():
            self._obs.setdefault(seat, _SeatObservation())

    def _capture_initial_stacks(self) -> None:
        record = self._current
        if record is None:
            return
        for seat, player in record.players.items():
            if player.stack_start is not None:
                continue
            obs = self._obs.get(seat)
            if obs is not None and obs.stack is not None:
                player.stack_start = obs.stack
        hero = record.players.get(HERO_SEAT)
        if hero is not None and record.hero_stack_start is None:
            record.hero_stack_start = hero.stack_start

    def _backfill_hero_position(self) -> None:
        record = self._current
        if record is None:
            return
        hero = record.players.get(HERO_SEAT)
        if hero is not None and record.hero_position is None:
            record.hero_position = hero.position

    def _observe_actions(
        self,
        labels: Dict[str, str],
        current_stacks: Dict[str, Optional[float]],
        board_text: str,
        pot: Optional[float],
    ) -> None:
        record = self._current
        if record is None:
            return
        events: List[Tuple[str, str, str, Optional[str]]] = []
        pending_updates: List[Tuple[str, Optional[float]]] = []

        for seat, obs in list(self._obs.items()):
            raw = labels.get(seat)
            action = normalize_action(raw)
            if obs.folded or obs.allin:
                continue
            if action is not None and action != obs.label:
                events.append(("new", seat, action, raw))
                obs.label = action
                obs.raw_label = raw or ""
            elif action is not None:
                obs.raw_label = raw or obs.raw_label
                cur = current_stacks.get(seat)
                # The game's stack labels can lag the action label and can be
                # mis-read.  Treat a same-label stack decrease as the delayed
                # settlement of this seat's most recent action, never as a new
                # repeat action.  A repeated action with the same label is
                # inherently ambiguous without a label change; recording a
                # false call/raise is worse than missing such an edge case.
                if (
                    action in BETTING_ACTIONS
                    and cur is not None
                    and obs.stack is not None
                    and obs.stack - cur > 0.5
                    and obs.last_action is not None
                ):
                    pending_updates.append((seat, cur))
        # If we are at the start of a street and see labels immediately, this
        # loop records them as new actions.  The game clears labels on street
        # transitions, which is reflected in _enter_street().
        events.sort(key=lambda event: self._event_sort_key(event[1]))
        for kind, seat, action, raw in events:
            obs = self._obs.get(seat)
            if obs is None:
                continue
            cur = current_stacks.get(seat)
            before = obs.stack
            if action in CHECK_FOLD:
                amount: Optional[float] = 0.0
            elif before is not None and cur is not None and before - cur > 0.5:
                amount = before - cur
            else:
                amount = None
            seq = self._seq + 1
            record_obj = ActionRecord(
                hand=record.number,
                seq=seq,
                street=record.street,
                detected_at=_now_iso(),
                seat=seat,
                position=(record.players.get(seat).position if record.players.get(seat) else None),
                is_hero=(seat == HERO_SEAT),
                action=action,
                raw_action=raw or obs.raw_label,
                amount=amount,
                stack_after=cur,
                pot_after=pot,
                board=board_text,
                hero_cards=record.hero_cards,
            )
            record.actions.append(record_obj)
            self._seq = seq
            obs.label = action
            obs.last_action = record_obj
            obs.stack_before_last_action = before
            if action == "fold":
                obs.folded = True
            elif action == "allin":
                obs.allin = True
            if obs.stack is None and cur is not None:
                obs.stack = cur
            if cur is not None:
                obs.stack = cur
            self._last_actor = seat
        # A betting action's stack label can update one frame after its label.
        # With no intervening action that is the same action, not a new one.
        for seat, cur in pending_updates:
            obs = self._obs.get(seat)
            if obs is None or obs.last_action is None or cur is None:
                continue
            before = obs.stack_before_last_action
            if before is not None and before - cur > 0.5:
                obs.last_action.amount = before - cur
                obs.last_action.stack_after = cur
            obs.stack = cur

    def _event_sort_key(self, seat: str) -> int:
        order = list(self._street_order or SEAT_ORDER)
        if self._last_actor in order:
            idx = order.index(self._last_actor)
            order = order[idx + 1 :] + order[: idx + 1]
        try:
            return order.index(seat)
        except ValueError:
            return len(order)

    def _positions_summary(
        self, record: HandRecord, positions: Optional[TablePositions]
    ) -> str:
        if positions is not None:
            summary = positions.summary()
            if summary:
                return summary
        parts = []
        for seat in SEAT_ORDER:
            player = record.players.get(seat)
            if player is None:
                continue
            stack = "?" if player.stack_start is None else f"{player.stack_start:,.0f}"
            pos = player.position or "?"
            hero = "*" if player.is_hero else ""
            parts.append(f"{seat}{hero}:{pos}:{stack}")
        return " ".join(parts)

    # ------------------------------------------------------------------ report
    def _write_report(self, final: bool = False) -> None:
        lines: List[str] = []
        lines.append("# Sohoo 手牌记录")
        lines.append("")
        lines.append(f"- 会话开始：{self.started_at}")
        if final:
            lines.append(f"- 会话结束：{_now_iso()}")
        lines.append(f"- 手牌数：{len(self._hands)}")
        lines.append(f"- 动作 CSV：`{os.path.basename(self.actions_path)}`")
        lines.append(f"- 手牌 CSV：`{os.path.basename(self.hands_path)}`")
        lines.append("")
        lines.append(
            "> 数据由自动化程序逐帧观察牌桌生成；动作顺序根据牌桌行动顺序推断。"
            "只包含屏幕上能观察到的动作，超时自动弃牌等隐藏动作可能缺失；动作金额由后手变化推断，"
            "受 OCR 及牌桌费用/奖池影响，可能为近似值。"
        )
        lines.append("")
        lines.append("## 资金曲线")
        lines.append("")
        if self._hands:
            table = [
                "| 手牌 | 结束时间 | Hero 后手 | 本手净变化 | 累计净变化 | 结果 |",
                "|---:|---|---:|---:|---:|---|",
            ]
            for h in self._hands:
                table.append(
                    "| {n} | {time} | {stack} | {net} | {cum} | {result} |".format(
                        n=h.number,
                        time=h.ended_at or "",
                        stack=_fmt_h(h.hero_stack_end),
                        net=_fmt_h(h.hero_net),
                        cum=_fmt_h(h.cumulative_net),
                        result=h.hero_result,
                    )
                )
            lines.extend(table)
            lines.append("")
            ends = [h.hero_stack_end for h in self._hands if h.hero_stack_end is not None]
            cumulative_values = [
                h.cumulative_net for h in self._hands if h.cumulative_net is not None
            ]
            if ends:
                lines.append(f"Hero 后手走势：`{_sparkline(ends)}`")
            if cumulative_values:
                lines.append(f"累计净变化走势：`{_sparkline(cumulative_values)}`")
            lines.append("")
        else:
            lines.append("（暂无已完成手牌）")
            lines.append("")
        for h in self._hands:
            lines.extend(self._hand_report_lines(h))
        try:
            with open(self.report_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines).rstrip() + "\n")
        except OSError:
            LOG.exception("could not write history report %s", self.report_path)

    def _hand_report_lines(self, h: HandRecord) -> List[str]:
        lines: List[str] = []
        lines.append(f"## 第 {h.number} 手")
        lines.append("")
        lines.append(f"- 时间：{h.started_at} → {h.ended_at or '进行中'}")
        lines.append(f"- 盲注：{_fmt_h(h.big_blind)} / 带入：{_fmt_h(h.buy_in)}")
        lines.append(f"- Hero：{h.hero_position or '?'}，手牌 `{h.hero_cards or '?'}`")
        lines.append(f"- 公共牌：`{h.board or '-'}`")
        lines.append(f"- 初始玩家：{h.positions_summary or '?'}")
        lines.append(
            "- 结果：Hero {start} → {end}（{net}），底池 {pot}，共 {count} 个动作".format(
                start=_fmt_h(h.hero_stack_start),
                end=_fmt_h(h.hero_stack_end),
                net=_fmt_h(h.hero_net),
                pot=_fmt_h(h.final_pot),
                count=len(h.actions),
            )
        )
        lines.append("")
        lines.append("### 行动路径")
        lines.append("")
        if not h.actions:
            lines.append("- （未观测到行动）")
            lines.append("")
            return lines
        for street in STREETS + ("unknown",):
            street_actions = [a for a in h.actions if a.street == street]
            if not street_actions:
                continue
            lines.append(f"#### {street}")
            lines.append("")
            for a in street_actions:
                who = f"{a.seat}{'*' if a.is_hero else ''} ({a.position or '?'})"
                text = f"- {a.seq}. {who}：{a.action}"
                if a.amount is not None:
                    text += f"，投入 {_fmt_h(a.amount)}"
                text += f"，后手 {_fmt_h(a.stack_after)}"
                if a.pot_after is not None:
                    text += f"，底池 {_fmt_h(a.pot_after)}"
                lines.append(text)
            lines.append("")
        return lines
