"""Main automation loop for the Sohoo poker stability test."""
from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np
import objc

from .ai_advisor import AIConfig, AIDecisionAdvisor
from .cards import Card, CardRecognizer
from .decision import Decision, DecisionEngine, PRESETS
from .db import default_db_path
from .history import HandHistory
from .mirror import Mirror
from .ocr import OCR, TextItem, compact, joined_text
from .positions import (
    HERO_SEAT,
    SEAT_ORDER,
    TablePositions,
    read_seat_snapshot,
    read_table_positions,
)
from .screen import (
    action_bar_is_active,
    STATE_BACK,
    STATE_BET,
    STATE_CHAT,
    STATE_CONFIRM,
    STATE_EMOTE,
    STATE_GAME,
    STATE_LEAVE,
    STATE_LEVEL,
    STATE_LOBBY,
    STATE_SEAT,
    STATE_PROFILE,
    STATE_UNKNOWN,
    STATE_WAITING,
    ActionBar,
    classify,
    parse_action_bar,
    parse_bet_panel,
    parse_blind,
    parse_buyin_range,
    parse_pot,
)
from .social import PxRect, SocialManager, SpatialClicker

LOG = logging.getLogger("sohoo")

# Normalised rectangles for UI elements that have no readable text.
BACK_BUTTON = PxRect(0.045, 0.094, 0.109, 0.189)
CHAT_BUTTON = PxRect(0.044, 0.226, 0.098, 0.318)
SELF_AVATAR = PxRect(0.295, 0.640, 0.392, 0.760)
SEAT_BUTTON = PxRect(0.628, 0.735, 0.700, 0.810)
LEVEL_MINUS = PxRect(0.173, 0.586, 0.202, 0.638)
LEVEL_PLUS = PxRect(0.798, 0.586, 0.827, 0.638)
CLOSE_OVERLAY_POINT = PxRect(0.73, 0.16, 0.80, 0.25)
PROFILE_CLOSE = PxRect(0.282, 0.132, 0.314, 0.178)
# The top-right X of the table-selection/level dialog.
LEVEL_CLOSE = PxRect(0.932, 0.150, 0.956, 0.195)

# Only narrow inert gaps between the avatars/buttons are used.  Wider regions
# (especially beside the left seat) can hit a player avatar and open a profile.
SAFE_IDLE_RECTS = [
    PxRect(0.205, 0.11, 0.255, 0.33),   # background left of top-left avatar
    PxRect(0.745, 0.11, 0.795, 0.33),   # background right of top-right avatar
    PxRect(0.235, 0.40, 0.270, 0.54),   # gap between left and top-left seats
    PxRect(0.730, 0.40, 0.755, 0.54),   # gap between top-right and right seats
    PxRect(0.295, 0.42, 0.330, 0.56),   # felt left of community cards
    PxRect(0.675, 0.42, 0.705, 0.56),   # felt right of community cards
]

RESET_STATES = {
    STATE_WAITING,
    STATE_SEAT,
    STATE_LOBBY,
    STATE_LEVEL,
    STATE_BACK,
    STATE_LEAVE,
}
END_STATES = RESET_STATES
EXIT_TIMEOUT = 25.0
MAX_LEVEL_CLICKS = 40
# Human-like delay before executing the AI decision.  It scales with the chips
# at risk relative to our remaining stack, but is capped so the 10s game timer
# still has time for the click (and the bet-sizing panel for a raise).
TURN_ACTION_BUDGET = 8.5
ACTION_DELAY_RESERVE_SIMPLE = 1.2
ACTION_DELAY_RESERVE_RAISE = 1.6


@dataclass
class PendingRaise:
    preset: Optional[str]
    since: float


class Bot:
    def __init__(
        self,
        level_bb: int,
        hands: int,
        *,
        dry_run: bool = False,
        debug: bool = False,
        debug_dir: Optional[str] = None,
        social: bool = True,
        entropy: bool = True,
        seed: Optional[int] = None,
        max_minutes: float = 30.0,
        ai_config: Optional[AIConfig] = None,
        db_path: Optional[str] = None,
        history_stem: Optional[str] = None,
    ):
        self.level_bb = int(level_bb)
        self.goal_hands = int(hands)
        self.dry_run = dry_run
        self.debug = debug
        self.debug_dir = debug_dir
        self.max_seconds = max_minutes * 60.0
        self.seed = seed
        self.rng = random.Random(seed)
        self.mirror = Mirror()
        self.ocr = OCR()
        self.cards = CardRecognizer()
        self.advisor: DecisionEngine = AIDecisionAdvisor(ai_config or AIConfig())
        self.buyin_amount: Optional[float] = None
        self.buyin_min: Optional[float] = None
        self.buyin_max: Optional[float] = None
        self._last_buyin_logged: Optional[tuple] = None
        self.switch_min_hands = 30
        self.switch_max_hands = 50
        self.switch_buyin_multiple = 2.0
        self.switch_interval = self.rng.randint(
            self.switch_min_hands, self.switch_max_hands
        )
        self.last_switch_hand = 0
        self.db_path = db_path or default_db_path()
        self.history = HandHistory(self.db_path, history_stem)
        self._last_heartbeat = 0.0
        self.clicker = SpatialClicker(seed=seed)
        self.social = SocialManager(enabled=social, seed=seed)
        self.entropy_enabled = entropy
        self.social_enabled = social

        self.hand_count = 0
        self.hand_counted = False
        self.hand_positions: Optional[TablePositions] = None
        self.current_hole: Optional[Tuple[Card, Card]] = None
        self.current_board: Optional[List[Card]] = None
        self.board_ignore_until = 0.0
        self.new_hand_candidate_key = None
        self.new_hand_frames = 0
        self.current_hand_started_at = 0.0
        self.final_hand_deadline: Optional[float] = None
        self.at_table = False
        self.last_state: Optional[str] = None
        self.done = False
        self.exiting = False
        self.exit_started_at = 0.0
        self.ui_goal: Optional[str] = None  # switch | exit
        self.ui_switched_at = 0.0

        # turn / action state
        self.acted_signature = None
        self.acted_at = 0.0
        self.acted_retries = 0
        self.current_turn_sig = None
        self.turn_deadline: Optional[float] = None
        self.bar_visible = False
        self.turn_clicks = 0
        self.action_delay_min = 1.0
        self.action_delay_max = 4.0
        self.action_delay_applied = False
        self.active_no_bar_since: Optional[float] = None
        self.last_raise_context = None
        self.acted_this_hand = False
        self.pending_raise: Optional[PendingRaise] = None
        self.panel_acted_at = 0.0
        self.panel_preset_clicked = False
        self.panel_confirm_clicked = False
        self.panel_click_index = 0
        self.panel_seen = False
        self.bet_phase = 0
        self.bet_chosen: Optional[str] = None
        self.bet_initial_target: Optional[float] = None
        self.bet_max_amount: Optional[float] = None
        self.bet_preset_click_at = 0.0
        self.bet_confirm_click_at = 0.0
        self.bet_fallback_at = 0.0
        self.bet_last_target: Optional[float] = None
        self.last_action_desc = ""

        # navigation state
        self.lobby_click_at = 0.0
        self.level_click_at = 0.0
        self.level_click_value: Optional[float] = None
        self.level_click_count = 0
        self.level_last_value: Optional[float] = None
        self.start_click_at = 0.0
        self.seat_prompt_since: Optional[float] = None
        self.seat_click_count = 0
        self.seat_last_click_at = 0.0
        self.switch_attempts = 0
        self.seat_filled_notice = ""
        self.nav_last_click_at = 0.0
        self.menu_click_at = 0.0

        # social / entropy timers
        # Idle clicks are armed when a hand starts, not when Bot is created:
        # lobby/level/seat setup can take longer than the first delay, which
        # previously caused an immediate idle click on entering the table.
        self.next_idle_at: Optional[float] = None
        self.next_social_retry_at = 0.0
        self.social_sequence = False
        self.social_in_progress = False
        self.profile_close_attempts = 0
        self.debug_seq = 0
        self._consecutive_errors = 0
        self._last_unknown_log = 0.0
        self._last_state_log = 0.0

    # ------------------------------------------------------------------ utils
    def _log(self, level: int, msg: str, *args):
        LOG.log(level, msg, *args)

    def _save_debug(self, frame, tag: str):
        if not self.debug or not self.debug_dir:
            return
        try:
            os.makedirs(self.debug_dir, exist_ok=True)
            self.debug_seq += 1
            path = os.path.join(self.debug_dir, f"{self.debug_seq:04d}_{tag}.jpg")
            cv2.imwrite(path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        except Exception:
            pass

    def _click_rect(self, rect: PxRect, label: str):
        nx, ny = self.clicker.jitter_inside_button(rect.x0, rect.y0, rect.x1, rect.y1)
        if self.dry_run:
            self._log(logging.INFO, "DRY-RUN click %s at (%.3f, %.3f)", label, nx, ny)
        else:
            self.mirror.click_norm(nx, ny)
        self.clicker.record(nx, ny)
        self._log(logging.INFO, "click %s at (%.3f, %.3f) entropy=%.2f", label, nx, ny, self.clicker.entropy())

    def _click_item(self, item, width: int, height: int, label: str):
        rect = PxRect(item.x0 / width, item.y0 / height, item.x1 / width, item.y1 / height)
        self._click_rect(rect, label)

    def _click_item_center(self, item, label: str):
        # used when the text item is very small; jittering inside the text box
        # is still safe and keeps click coordinates dispersed
        nx = item.cx
        ny = item.cy
        if self.dry_run:
            self._log(logging.INFO, "DRY-RUN click %s at (%.3f, %.3f)", label, nx, ny)
        else:
            self.mirror.click_norm(nx, ny)
        self.clicker.record(nx, ny)

    def _find_item(self, items, needles, *, x0=None, x1=None, y0=None, y1=None, width=None, height=None):
        for it in items:
            t = compact(it.text)
            if not any(n in t for n in needles):
                continue
            if width is not None:
                if x0 is not None and it.cx < x0 * width:
                    continue
                if x1 is not None and it.cx > x1 * width:
                    continue
            if height is not None:
                if y0 is not None and it.cy < y0 * height:
                    continue
                if y1 is not None and it.cy > y1 * height:
                    continue
            return it
        return None

    # ------------------------------------------------------------- state reset
    def _reset_hand_state(self):
        if getattr(self, "history", None) is not None:
            self.history.end_hand(
                board=self.current_board,
                positions=self.hand_positions,
                reason="hand end",
            )
        self.hand_counted = False
        self.acted_this_hand = False
        self.acted_signature = None
        self.acted_at = 0.0
        self.acted_retries = 0
        self.current_turn_sig = None
        self.turn_deadline = None
        self.bar_visible = False
        self.turn_clicks = 0
        self.action_delay_applied = False
        self.active_no_bar_since = None
        self.last_raise_context = None
        self.pending_raise = None
        self.hand_positions = None
        self.current_hole = None
        self.current_board = None
        self.new_hand_candidate_key = None
        self.new_hand_frames = 0
        self.hero_allin = False
        self._pos_items_frame = None
        self._pos_items_cache = None
        self._pos_items_high_res = None
        self.final_hand_deadline = None
        self.panel_acted_at = 0.0
        self.panel_preset_clicked = False
        self.panel_confirm_clicked = False
        self.panel_click_index = 0
        self.panel_seen = False
        self._reset_bet_flow()

    def _reset_bet_flow(self):
        self.bet_phase = 0
        self.bet_chosen = None
        self.bet_initial_target = None
        self.bet_max_amount = None
        self.bet_preset_click_at = 0.0
        self.bet_confirm_click_at = 0.0
        self.bet_fallback_at = 0.0
        self.bet_last_target = None
        self.panel_seen = False

    def _start_hand(self, hole: Tuple[Card, Card], board: List[Card], now: float):
        self.hand_count += 1
        self.hand_counted = True
        self.current_hole = hole
        # A new hand always starts preflop; the board is empty.  Ignore any
        # stale board cards that may still be fading out for a moment.
        self.current_board = []
        self.board_ignore_until = now + 1.0
        self.current_hand_started_at = now
        self.acted_signature = None
        self.acted_at = 0.0
        self.acted_retries = 0
        self.acted_this_hand = False
        self.turn_deadline = None
        self.current_turn_sig = None
        self.bar_visible = False
        self.turn_clicks = 0
        self.action_delay_applied = False
        self.active_no_bar_since = None
        self.last_raise_context = None
        self.pending_raise = None
        self.hand_positions = None
        self.new_hand_candidate_key = None
        self.new_hand_frames = 0
        self.hero_allin = False
        self._pos_items_frame = None
        self._pos_items_cache = None
        self._pos_items_high_res = None
        self._reset_bet_flow()
        if self.ui_goal == "switching":
            self._log(logging.INFO, "table switch completed; new hand started")
            self.ui_goal = None
        self.switch_attempts = 0
        if self.entropy_enabled:
            # Start this hand's idle clock only after the deal is really in
            # progress, not while we are still in the lobby/seat prompt.
            self.next_idle_at = now + self._idle_delay()
        self.social.plan_for_hand(self.hand_count, self.goal_hands)
        if self.hand_count >= self.goal_hands:
            self.final_hand_deadline = now + 240.0
        self.history.start_hand(
            self.hand_count,
            hole,
            [],
            None,
            buy_in=self.buyin_amount,
            big_blind=self.level_bb,
        )
        self._log(
            logging.INFO,
            "=== HAND %d/%d started: %s %s ===",
            self.hand_count,
            self.goal_hands,
            hole[0],
            hole[1],
        )

    # --------------------------------------------------------------- automation
    def run(self) -> bool:
        self._log(
            logging.INFO,
            "sohoo starting: level=%s (big blind %s), hands=%d, social=%s, entropy=%s, decision=%s",
            self.level_bb,
            self.level_bb,
            self.goal_hands,
            self.social_enabled,
            self.entropy_enabled,
            self.advisor.describe(),
        )
        self._log(
            logging.INFO,
            "history database: %s (session=%s)",
            self.history.db_path,
            self.history.stem,
        )
        self._log(
            logging.INFO,
            "table switch policy: every %d-%d hands while hero stack < %.1fx max buy-in",
            self.switch_min_hands,
            self.switch_max_hands,
            self.switch_buyin_multiple,
        )
        # A second Bot would fight the same iPhone Mirroring window.  Refuse
        # when another process has a fresh heartbeat for this database.  Web is
        # only a reader of this state and can stay open safely.
        existing = self.history.db.get_bot_status()
        if existing.get("running") and int(existing.get("pid") or -1) != os.getpid():
            self._log(
                logging.ERROR,
                "another Bot is already running (pid=%s, started=%s); refusing to start",
                existing.get("pid"),
                existing.get("started_at"),
            )
            try:
                self.history.close()
            except Exception:
                pass
            return False
        self.history.db.mark_bot_running(
            os.getpid(),
            level_bb=self.level_bb,
            goal_hands=self.goal_hands,
            hands_played=self.hand_count,
        )
        self._last_heartbeat = time.monotonic()
        started = time.monotonic()
        try:
            while not self.done:
                now_loop = time.monotonic()
                if now_loop - self._last_heartbeat >= 2.0:
                    try:
                        self.history.db.heartbeat_bot(self.hand_count)
                    except Exception:
                        LOG.exception("failed to update Bot heartbeat")
                    self._last_heartbeat = now_loop
                if time.monotonic() - started > self.max_seconds:
                    self._log(logging.ERROR, "global timeout reached; stopping bot")
                    break
                try:
                    with objc.autorelease_pool():
                        self.step()
                    self._consecutive_errors = 0
                except Exception:
                    self._consecutive_errors += 1
                    LOG.exception("error in step (consecutive=%d)", self._consecutive_errors)
                    if self._consecutive_errors >= 6:
                        self._log(logging.ERROR, "too many consecutive errors; stopping")
                        break
                    time.sleep(0.8)
                time.sleep(0.10)
        finally:
            try:
                self.history.db.mark_bot_stopped(hands_played=self.hand_count)
            except Exception:
                LOG.exception("failed to mark Bot stopped")
            try:
                self.history.close()
            except Exception:
                LOG.exception("failed to close hand history")
        self._log(
            logging.INFO,
            "sohoo finished: hands=%d/%d clicks=%d spatial_entropy=%.3f bits social=%s",
            self.hand_count,
            self.goal_hands,
            self.clicker.total,
            self.clicker.entropy(),
            self.social.sent_count,
        )
        return self.hand_count >= self.goal_hands

    def step(self):
        now = time.monotonic()
        frame = self.mirror.grab()
        height, width = frame.shape[:2]
        items = self.ocr.recognize_frame(frame, width, height)
        state = classify(items, width, height)
        hole = self.cards.read_hole(frame)
        board = self.cards.read_board(frame)

        if state == STATE_UNKNOWN and self.at_table:
            state = STATE_GAME
        if state != self.last_state:
            self._log(
                logging.INFO,
                "state: %s -> %s (hand %d, %.1fs)",
                self.last_state,
                state,
                self.hand_count,
                now - self.current_hand_started_at if self.current_hand_started_at else 0,
            )
            self._save_debug(frame, f"state_{state}")
            if state != STATE_SEAT:
                self.seat_prompt_since = None
                self.seat_click_count = 0
                self.seat_last_click_at = 0.0
            if state != STATE_LEVEL and self.last_state == STATE_LEVEL:
                self._clear_nav_state()
            if state != STATE_PROFILE:
                self.profile_close_attempts = 0
            self.last_state = state
        if state in (STATE_LOBBY, STATE_LEVEL):
            self.at_table = False
        elif state in (STATE_GAME, STATE_WAITING, STATE_SEAT, STATE_BET, STATE_BACK, STATE_LEAVE):
            self.at_table = True

        # Overlays that occlude the table must be closed before we evaluate turns.
        if state in (STATE_CHAT, STATE_EMOTE):
            if not self.social_in_progress:
                self._log(logging.INFO, "overlay %s detected; closing it", state)
                self._close_overlay(width, height)
            return

        if state == STATE_PROFILE:
            if now - self.menu_click_at > 1.0:
                if self.profile_close_attempts % 2 == 0:
                    self._log(logging.INFO, "player profile overlay detected; tapping outside to dismiss")
                    self._click_rect(CLOSE_OVERLAY_POINT, "dismiss player profile (outside tap)")
                else:
                    self._log(logging.INFO, "player profile still open; clicking its X")
                    self._click_rect(PROFILE_CLOSE, "close player profile (X)")
                self.menu_click_at = now
                self.profile_close_attempts += 1
            return

        if self.exiting:
            self._handle_exit_state(state, items, width, height, now)
            return

        # Detect a new deal even if the short inter-hand waiting screen was
        # missed.  Our own hole cards only change when a new hand is dealt.
        hole_key = self._hole_key(hole) if hole is not None else None
        current_key = self._hole_key(self.current_hole) if self.current_hole is not None else None
        new_hand_signal = bool(
            self.hand_counted
            and state == STATE_GAME
            and hole_key is not None
            and current_key is not None
            and hole_key != current_key
        )
        if new_hand_signal:
            if self.new_hand_candidate_key == hole_key:
                self.new_hand_frames += 1
            else:
                self.new_hand_candidate_key = hole_key
                self.new_hand_frames = 1
            if self.new_hand_frames < 2:
                self._log(
                    logging.INFO,
                    "hole cards changed to %s %s; confirming new hand",
                    hole[0],
                    hole[1],
                )
                return
            self._log(
                logging.INFO,
                "new hand detected from hole card change: %s %s (was %s %s)",
                hole[0],
                hole[1],
                self.current_hole[0],
                self.current_hole[1],
            )
            self.new_hand_candidate_key = None
            self.new_hand_frames = 0
            if self.hand_count >= self.goal_hands:
                self._begin_exit(state, items, width, height, now)
                return
            self._reset_hand_state()
            self._start_hand(hole, [], now)
            self.hand_positions = read_table_positions(
                frame, self._position_items(frame, items, width, height), width, height
            )
        else:
            self.new_hand_candidate_key = None
            self.new_hand_frames = 0

        # Update the current hand's cards.
        if self.hand_counted and state in (STATE_GAME, STATE_BET, STATE_CONFIRM):
            if hole is not None:
                self.current_hole = hole
            if len(board) in (0, 3, 4, 5) and now >= self.board_ignore_until:
                prev_len = len(self.current_board or [])
                if len(board) >= prev_len:
                    self.current_board = list(board)

        # End-of-hand / between-hands bookkeeping.
        if state == STATE_WAITING and self.hand_counted:
            # The waiting screen still shows final stacks but its small numbers
            # are easily confused with timers; keep the last in-game pot.
            self._observe_history(
                items, width, height, self.current_board, include_pot=False
            )
        if state in RESET_STATES:
            if self.hand_counted:
                self._log(logging.INFO, "hand %d ended (state=%s)", self.hand_count, state)
            self._reset_hand_state()

        # Count a newly dealt hand.
        if state == STATE_GAME and hole is not None:
            if self.hand_count >= self.goal_hands and not self.hand_counted:
                # final hand has already ended and another deal arrived
                self._begin_exit(state, items, width, height, now)
                return
            if not self.hand_counted:
                self._start_hand(hole, board, now)
                self.hand_positions = read_table_positions(
                    frame, self._position_items(frame, items, width, height), width, height
                )
        if state == STATE_GAME and not self.hand_counted and hole is None:
            # we may be at the tail of a hand after folding; do not count
            pass
        if (
            state == STATE_GAME
            and self.hand_counted
            and self.hand_positions is not None
            and self.hand_positions.dealer_seat is None
        ):
            # Keep trying to learn the dealer/positions until the labels are
            # available; cached thereafter.
            self.hand_positions = read_table_positions(
                frame,
                self._position_items(frame, items, width, height),
                width,
                height,
                previous=self.hand_positions,
            )

        # Final hand completion / deadline.
        if self.hand_count >= self.goal_hands:
            if state in END_STATES:
                self._begin_exit(state, items, width, height, now)
                return
            if self.final_hand_deadline is not None and now > self.final_hand_deadline:
                self._log(logging.WARNING, "final hand timed out; attempting to leave table")
                self._begin_exit(state, items, width, height, now)
                return

        if (
            self.hand_counted
            and state in (STATE_GAME, STATE_BET, STATE_CONFIRM)
        ):
            self._observe_history(items, width, height, self.current_board)

        if state == STATE_LOBBY:
            self._handle_lobby(items, width, height, now)
            return
        if state == STATE_LEVEL:
            self._handle_level(items, width, height, now)
            return
        if state == STATE_SEAT:
            self._handle_seat(items, frame, width, height, now)
            return
        if state == STATE_BACK:
            self._handle_back(items, width, height, now)
            return
        if state == STATE_LEAVE:
            self._handle_leave(items, width, height, now)
            return
        if state == STATE_CONFIRM:
            self._handle_confirm(items, width, height, now)
            return
        if state == STATE_BET:
            self._handle_bet_panel(items, frame, width, height, now)
            return
        if state == STATE_GAME:
            self._handle_in_game(items, frame, hole, board, width, height, now)
            return
        if state == STATE_WAITING:
            # waiting for the next hand: social/idle not allowed
            if self.ui_goal == "switching" and now - self.ui_switched_at > 0.5:
                self._log(logging.INFO, "table switch completed")
                self.ui_goal = None
            if self.ui_goal is None and self._should_switch_tables():
                self._start_periodic_table_switch(width, height, now)
            return
        if state == STATE_UNKNOWN:
            close = None
            for it in items:
                txt = it.text.strip()
                if txt in ("×", "x", "X", "✕", "✖") and it.cx > 0.80 * width and it.cy < 0.35 * height:
                    close = it
                    break
            if close is not None and now - self.menu_click_at > 1.5:
                self._log(logging.INFO, "unknown screen; clicking its top-right close button")
                self._click_item(close, width, height, "unknown close X")
                self.menu_click_at = now
                self._save_debug(frame, "unknown_close")
                return
            if now - self._last_unknown_log > 3.0:
                self._last_unknown_log = now
                self._log(
                    logging.WARNING,
                    "unknown screen; OCR=%s",
                    joined_text(items)[:300],
                )
                self._save_debug(frame, "unknown")
            return

    # ---------------------------------------------------------------- in-game
    def _handle_in_game(self, items, frame, hole, board, width, height, now):
        bar = parse_action_bar(items, width, height)
        active = action_bar_is_active(frame)
        if bar is not None and active:
            self.active_no_bar_since = None
            self._handle_my_turn(bar, items, frame, width, height, now)
            return
        if active and bar is None:
            # It is our turn (the buttons are red/green/orange) but OCR did
            # not give us usable labels.  Wait briefly, then click the red
            # fold button by colour so we never incur a timeout.
            if self.active_no_bar_since is None:
                self.active_no_bar_since = now
                self._log(logging.WARNING, "our turn detected by colour but action labels unreadable")
                return
            if now - self.active_no_bar_since < 1.5:
                return
            # Colour alone can be a showdown/all-in animation.  Without
            # readable action labels we cannot know which options are offered,
            # so do not click blindly.
            self._log(logging.WARNING, "colour suggests our turn but action labels are unreadable; waiting")
            return
        self.active_no_bar_since = None
        # Not our turn.  A purple/blue action bar may still show the current
        # actor's choices; only the coloured bar (and the glow on our avatar)
        # means it is our decision.
        self.acted_signature = None
        self.acted_retries = 0
        self.current_turn_sig = None
        self.turn_deadline = None
        self.bar_visible = False
        self.turn_clicks = 0
        self.action_delay_applied = False
        # Clear a pending raise if the bet panel never appeared.
        if self.pending_raise is not None and now - self.pending_raise.since > 2.0:
            self._log(logging.INFO, "raise flow finished; clearing pending raise")
            self.pending_raise = None
            self._clear_panel_flags()
            self._reset_bet_flow()
        else:
            self._clear_panel_flags()
        # Opportunities to act like a human while opponents are acting.
        if self.social_enabled and self.social.ready(now) and self.acted_this_hand and now >= self.next_social_retry_at:
            kind = self.social.take_pending()
            if kind is not None:
                self._do_social(kind, frame, width, height)
                return
        if self.entropy_enabled and self.next_idle_at is not None and now >= self.next_idle_at:
            self._idle_click(width, height, now)

    def _clear_panel_flags(self):
        self.panel_acted_at = 0.0
        self.panel_preset_clicked = False
        self.panel_confirm_clicked = False
        self.panel_click_index = 0

    def _observe_history(self, items, width, height, board, include_pot: bool = True):
        """Feed one frame of seat labels/stacks to the hand recorder."""
        if not self.hand_counted or getattr(self, "history", None) is None:
            return
        labels, stacks = read_seat_snapshot(items, width, height)
        board_cards = board or []
        pot = None
        if include_pot:
            try:
                pot = parse_pot(items, len(board_cards), width, height)
            except Exception:
                pot = None
        self.history.observe(
            hand_number=self.hand_count,
            board=board_cards,
            labels=labels,
            stacks=stacks,
            pot=pot,
            positions=self.hand_positions,
        )

    def _position_items(self, frame, items, width, height, high_res: bool = True):
        """Combine normal OCR with an optional upscaled pass for seat text.

        The top seats' stack labels and blinds are small enough that Vision can
        miss them at 1x.  We only pay for the 2x pass at hand start (and while
        the dealer is still unknown); mid-hand turns use the cheap 1x OCR and
        the frozen lineup from the hand start.
        """
        if (
            self._pos_items_frame is frame
            and self._pos_items_cache is not None
            and self._pos_items_high_res == high_res
        ):
            return self._pos_items_cache
        merged = list(items)
        if high_res:
            try:
                up = cv2.resize(frame, (width * 2, height * 2), interpolation=cv2.INTER_CUBIC)
                hi = self.ocr.recognize_frame(up, width * 2, height * 2, jpeg_quality=95)
                cutoff = 0.84 * height
                for it in hi:
                    x0, y0 = it.x0 / 2.0, it.y0 / 2.0
                    x1, y1 = it.x1 / 2.0, it.y1 / 2.0
                    if y0 > cutoff:
                        continue
                    merged.append(TextItem(it.text, it.confidence, x0, y0, x1, y1))
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException:
                # The 2x pass is optional; never let a Vision failure crash the
                # automation loop.  The normal 1x OCR results are still used.
                LOG.exception("high-resolution position OCR failed; continuing with 1x OCR")
        self._pos_items_frame = frame
        self._pos_items_cache = merged
        self._pos_items_high_res = high_res
        return merged

    @staticmethod
    def _hole_key(hole):
        return tuple(sorted(c.key() for c in hole))

    @staticmethod
    def _bar_sig(bar: ActionBar):
        amt = None if bar.call_amount is None else round(float(bar.call_amount), 2)
        return (bar.call_kind, amt, bar.raise_is_allin, bar.raise_btn is not None, bar.fold is not None)

    def _decision_table(self, positions: TablePositions, bar: ActionBar) -> dict:
        """Serializable table context for the AI decision engine."""
        players = []
        for seat in SEAT_ORDER:
            st = positions.seats.get(seat)
            if st is None or not st.occupied:
                continue
            players.append(
                {
                    "seat": seat,
                    "position": st.position,
                    "stack": st.stack,
                    "folded": bool(st.folded),
                    "is_hero": bool(st.is_hero),
                    "last_action": st.label or None,
                }
            )
        available = []
        if bar.fold is not None:
            available.append("fold")
        if bar.call is not None:
            available.append("check" if bar.call_kind == "check" else "call")
        if bar.raise_btn is not None:
            available.append("raise")
        action_history = []
        history = getattr(self, "history", None)
        getter = getattr(history, "current_action_path", None) if history else None
        if callable(getter):
            action_history = getter()
        return {
            "hand_number": self.hand_count,
            "big_blind": self.level_bb,
            "players": players,
            "action_history": action_history,
            "available_actions": available,
            "allowed_presets": list(PRESETS),
            "call_kind": bar.call_kind,
            "call_is_allin": bar.call_kind == "call_allin",
            "dealer_seat": positions.dealer_seat,
        }

    def _sync_live_positions(self, positions: TablePositions) -> None:
        """Apply the per-frame history observations to positions for the AI.

        Positions are only parsed at hand start and on our turns, so folded
        seats/stacks/current-street action labels can be stale by the time we
        act.  The history recorder observes every frame; merge its current
        state so live opponents, hero stack and last actions are accurate.
        """
        if not getattr(self, "history", None):
            return
        snapshot = self.history.current_seat_state()
        if not snapshot:
            return
        for seat, state in snapshot.items():
            st = positions.seats.get(seat)
            if st is None:
                continue
            if seat != HERO_SEAT and state.get("folded"):
                st.folded = True
            stack = state.get("stack")
            if stack is not None:
                st.stack = float(stack)
            st.label = str(state.get("last_action") or "")
        positions.refresh_live_state()

    def _clamp_decision(self, decision, bar, call_amount):
        """Enforce the game's actual buttons and basic dominated-action rules."""
        if (
            decision.action == "check_call"
            and (call_amount is None or call_amount <= 0)
            and bar.call_kind != "check"
        ):
            decision.action = "fold"
            decision.preset = None
            decision.reason = (
                decision.reason + "; " if decision.reason else ""
            ) + "wanted check but not offered -> fold"
        if (
            decision.action == "fold"
            and bar.call is not None
            and bar.call_kind == "check"
        ):
            self._log(
                logging.WARNING,
                "free check available but AI returned fold; overriding to check",
            )
            decision.action = "check_call"
            decision.preset = None
            decision.reason = (
                decision.reason + "; " if decision.reason else ""
            ) + "free check available -> check"
        return decision

    def _strategy_delay_seconds(self, decision, bar, pot, my_stack):
        """Delay before executing an AI decision, scaled by stack at risk.

        Small calls (or folds/checks) use the minimum 1s; calls/escalations
        committing the whole stack use the maximum 4s.  A raise is estimated
        from its pot-based preset.
        """
        min_delay = max(0.0, float(self.action_delay_min))
        max_delay = max(min_delay, float(self.action_delay_max))
        if my_stack is None or my_stack <= 0:
            return min_delay
        stack = float(my_stack)
        risk = 0.0
        if decision.action == "check_call":
            if bar.call_kind == "call_allin":
                risk = stack
            elif bar.call_amount is not None and bar.call_amount > 0:
                risk = float(bar.call_amount)
        elif decision.action == "raise":
            if decision.preset == "ALL IN" or bar.raise_is_allin:
                risk = stack
            else:
                factor = {"1/2底池": 0.5, "全底池": 1.0, "2倍底池": 2.0}.get(
                    decision.preset
                )
                call = float(bar.call_amount or 0.0)
                risk = call + (factor * float(pot or 0.0) if factor is not None else 0.0)
        ratio = max(0.0, min(1.0, risk / stack))
        return min_delay + (max_delay - min_delay) * ratio

    def _apply_action_delay(self, decision, bar, pot, my_stack, now):
        """Sleep like a human about to execute the AI decision.

        The sleep is deliberately capped against the turn deadline so a slow
        AI response or a raise's bet-sizing panel cannot make us miss the
        game's 10s timer.
        """
        if self.action_delay_applied:
            return now
        desired = self._strategy_delay_seconds(decision, bar, pot, my_stack)
        cap = None
        if self.turn_deadline is not None:
            reserve = (
                ACTION_DELAY_RESERVE_RAISE
                if decision.action == "raise"
                else ACTION_DELAY_RESERVE_SIMPLE
            )
            cap = max(0.0, self.turn_deadline - now - reserve)
        actual = desired if cap is None else min(desired, cap)
        if cap is not None and actual < desired - 0.01:
            self._log(
                logging.INFO,
                "THINK delay capped %.2fs -> %.2fs (turn budget)",
                desired,
                actual,
            )
        if actual > 0:
            time.sleep(actual)
        self._log(
            logging.INFO,
            "THINK delay %.2fs (action=%s, call=%s, stack=%s)",
            actual,
            decision.action,
            f"{bar.call_amount:,.0f}" if bar.call_amount is not None else "?",
            f"{my_stack:,.0f}" if my_stack is not None else "?",
        )
        self.action_delay_applied = True
        return time.monotonic()

    def _handle_my_turn(self, bar: ActionBar, items, frame, width, height, now):
        sig = self._bar_sig(bar)
        if not self.bar_visible:
            self.bar_visible = True
            self.current_turn_sig = sig
            self.turn_deadline = now + TURN_ACTION_BUDGET
            self.turn_clicks = 0
            self.action_delay_applied = False
        elif sig != self.current_turn_sig:
            if now - self.acted_at > 1.2 and self.turn_clicks > 0:
                # A new street/decision appeared without an observed gap.
                self.current_turn_sig = sig
                self.turn_deadline = now + TURN_ACTION_BUDGET
                self.turn_clicks = 0
                self.action_delay_applied = False
            else:
                self.current_turn_sig = sig
        if self.acted_at and now - self.acted_at < 1.2:
            return
        if self.turn_clicks >= 3:
            self._log(logging.WARNING, "same turn still visible after 3 clicks; using safe fallback")
            self._fallback_action(bar, width, height, "retry-exhausted")
            return
        if self.turn_deadline is not None and now > self.turn_deadline:
            self._fallback_action(bar, width, height, "turn-deadline")
            return
        if bar.call is None and bar.raise_btn is None:
            # Only fold is offered by the game (e.g. facing an all-in with no
            # check/call option).  Respect the offered options instead of
            # waiting for a button that does not exist.
            self._log(logging.INFO, "only fold is available; folding")
            now = self._apply_action_delay(
                Decision("fold"), bar, None, None, time.monotonic()
            )
            if bar.fold is not None:
                self._click_item(bar.fold, width, height, "fold (only option)")
                self.last_action_desc = "fold (only option)"
            self.pending_raise = None
            self._reset_bet_flow()
            self.acted_at = now
            self.turn_clicks += 1
            self.acted_this_hand = True
            return

        # Parse the context for this decision.  Positions are cached for the
        # whole hand because the SB/BB labels are replaced by action labels
        # once players start to act.
        positions = read_table_positions(
            frame,
            self._position_items(frame, items, width, height, high_res=False),
            width,
            height,
            previous=self.hand_positions,
        )
        self._sync_live_positions(positions)
        self.hand_positions = positions
        opp = positions.live_opponents
        hero = self.current_hole or self.cards.read_hole(frame)
        board_cards = self.current_board
        if board_cards is None:
            board_cards = self.cards.read_board(frame)
        if hero is None:
            self._log(logging.WARNING, "my turn but hole cards unavailable; waiting for next frame")
            if self.turn_deadline is not None and now > self.turn_deadline:
                self._fallback_action(bar, width, height, "no-cards")
            return
        if board_cards is None or len(board_cards) not in (0, 3, 4, 5):
            board_cards = []
        call_amount = self._call_amount(bar, positions)
        if bar.call_kind == "call" and call_amount is None:
            self._log(logging.WARNING, "call amount missing from action bar %s", bar.bottom_text)
            if self.turn_deadline is not None and now > self.turn_deadline:
                self._fallback_action(bar, width, height, "no-call-amount")
            return
        pot = parse_pot(items, len(board_cards), width, height)
        after_ratio = positions.late_ratio_preflop if len(board_cards) == 0 else positions.late_ratio_postflop
        if after_ratio is None:
            after_ratio = positions.late_ratio
        live_players = positions.live_players
        my_stack = positions.seats.get("BL").stack if positions.seats.get("BL") else None

        # Validate duplicates (recognition safety).
        cards_all = list(hero) + list(board_cards)
        keys = [c.key() for c in cards_all]
        if len(set(keys)) != len(keys):
            self._log(logging.WARNING, "duplicate card detected in recognition: %s", [str(c) for c in cards_all])
            if self.turn_deadline is not None and now > self.turn_deadline:
                self._fallback_action(bar, width, height, "duplicate-cards")
            return

        self._log(
            logging.INFO,
            "POS h=%d: D=%s(icon=%s/%.2f) SB=%s BB=%s my=%s notes=%s",
            self.hand_count,
            positions.dealer_seat,
            positions.dealer_icon_seat,
            positions.dealer_icon[2] if positions.dealer_icon else -1.0,
            positions.sb_seat,
            positions.bb_seat,
            positions.my_position,
            positions.notes,
        )
        self._log(
            logging.INFO,
            "TURN h=%d: hero=%s board=%s pos=%s seat_summary=[%s] live_opp=%d pot=%s call=%s kind=%s raise=%s pots=%s",
            self.hand_count,
            " ".join(str(c) for c in hero),
            " ".join(str(c) for c in board_cards) or "-",
            positions.my_position,
            positions.summary(),
            opp,
            f"{pot:,.0f}" if pot is not None else "?",
            f"{call_amount:,.0f}" if call_amount is not None else "?",
            bar.call_kind,
            bar.raise_btn.text if bar.raise_btn else None,
            bar.bottom_text,
        )
        self._save_debug(frame, f"turn_h{self.hand_count}")
        try:
            decision = self.advisor.decide(
                hero,
                board_cards,
                max(1, opp),
                call_amount,
                pot=pot,
                can_raise=bar.raise_btn is not None,
                raise_is_allin=bar.raise_is_allin,
                after_ratio=after_ratio,
                position=positions.my_position,
                effective_stack=positions.effective_stack,
                my_stack=my_stack,
                live_players=live_players,
                table=self._decision_table(positions, bar),
            )
        except Exception:
            LOG.exception("AI decision failed; folding/checking for safety")
            decision = Decision(
                "check_call" if bar.call_kind == "check" else "fold",
                None,
                "AI decision failed; safe fallback",
                fallback=True,
            )
        # The strategy speaks in fold / check-or-call / raise terms.  Clamp it
        # to the buttons the game actually offers and forbid folding when a
        # check is free.
        decision = self._clamp_decision(decision, bar, call_amount)
        self._log(
            logging.INFO,
            "DECISION: %s preset=%s%s",
            decision.action,
            decision.preset,
            f" reason={decision.reason}" if decision.reason else "",
        )

        if not self.dry_run:
            street = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}.get(
                len(board_cards), "unknown"
            )
            pot_odds = None
            if call_amount and call_amount > 0 and pot is not None and pot > 0:
                pot_odds = float(call_amount) / (float(pot) + float(call_amount))
            self.history.record_decision(
                decision,
                street=street,
                position=positions.my_position,
                opponents=opp,
                call_amount=call_amount,
                pot=pot,
                pot_odds=pot_odds,
            )

        if self.dry_run:
            self._log(logging.INFO, "DRY-RUN would execute %s", decision.action)
            self.acted_signature = sig
            self.acted_at = now
            self.acted_retries += 1
            self.turn_clicks += 1
            self.acted_this_hand = True
            return

        now = self._apply_action_delay(
            decision, bar, pot, my_stack, time.monotonic()
        )

        if decision.action == "fold":
            target = bar.fold or bar.call
            if target is None:
                self._log(logging.ERROR, "fold requested but no fold/call button visible")
                return
            self._click_item(target, width, height, "fold")
            self.last_action_desc = "fold"
            self.pending_raise = None
            self._reset_bet_flow()
        elif decision.action == "check_call":
            target = bar.call
            if target is None:
                self._log(logging.ERROR, "call/check requested but button not visible")
                return
            self._click_item(target, width, height, "check/call")
            self.last_action_desc = "check/call"
            if bar.call_kind == "call_allin" or (
                my_stack is not None and call_amount is not None and call_amount >= my_stack - 1
            ):
                self.hero_allin = True
            self.pending_raise = None
            self._reset_bet_flow()
        else:  # raise
            target = bar.raise_btn
            if target is None:
                self._log(logging.WARNING, "raise requested but no raise button; calling instead")
                target = bar.call
                if target is None:
                    return
                self._click_item(target, width, height, "call (no raise button)")
                self.last_action_desc = "check/call"
            else:
                self.last_raise_context = {
                    "pot": pot,
                    "call": float(call_amount or 0.0),
                    "my_stack": my_stack,
                    "desired": decision.preset,
                }
                self._click_item(target, width, height, "raise")
                preset = "ALL IN" if bar.raise_is_allin else decision.preset
                self.pending_raise = PendingRaise(preset=preset, since=now)
                self._reset_bet_flow()
                self.bet_phase = 0
                self.last_action_desc = f"raise->{preset}"
        self.acted_signature = sig
        self.acted_at = now
        self.acted_retries += 1
        self.turn_clicks += 1
        self.acted_this_hand = True
        self._clear_panel_flags()

    def _call_amount(self, bar: ActionBar, positions: TablePositions) -> Optional[float]:
        if bar.call_kind == "check":
            return 0.0
        if bar.call_kind == "call":
            return bar.call_amount
        if bar.call_kind == "call_allin":
            st = positions.seats.get("BL")
            return st.stack if st and st.stack is not None else bar.call_amount
        return bar.call_amount

    def _fallback_action(self, bar: ActionBar, width, height, reason: str):
        # Checking is free; preferring a check avoids burning chips when the
        # game logic is uncertain.
        self._log(logging.WARNING, "fallback action (%s)", reason)
        if bar.call_kind == "check" and bar.call is not None:
            self._click_item(bar.call, width, height, "fallback check")
            self.last_action_desc = "fallback check"
        elif bar.fold is not None:
            self._click_item(bar.fold, width, height, "fallback fold")
            self.last_action_desc = "fallback fold"
        elif bar.call is not None:
            self._click_item(bar.call, width, height, "fallback call")
            self.last_action_desc = "fallback call"
        self.acted_signature = self._bar_sig(bar)
        self.acted_at = time.monotonic()
        self.acted_retries += 1
        self.turn_clicks += 1
        self.acted_this_hand = True

    # -------------------------------------------------------------- bet panel
    def _handle_bet_panel(self, items, frame, width, height, now):
        panel = parse_bet_panel(items, width, height, frame)
        self.panel_seen = True
        bar = parse_action_bar(items, width, height)
        # Safety: never let the 10s timer expire while the sizing panel is open.
        if self.turn_deadline is not None and now > self.turn_deadline - 0.4:
            self._fallback_from_panel(bar, items, width, height, now, "panel deadline")
            return

        if self.bet_phase == 0:
            if panel.confirm is None:
                if self.pending_raise and now - self.pending_raise.since > 5.0:
                    self._fallback_from_panel(bar, items, width, height, now, "panel confirm missing")
                return
            desired = self.pending_raise.preset if self.pending_raise else None
            if desired is None:
                self._log(logging.INFO, "bet panel opened without a desired preset; confirming default")
                self._click_item(panel.confirm, width, height, "confirm default bet")
                self.bet_phase = 2
                self.bet_confirm_click_at = now
                self.panel_acted_at = now
                self.panel_confirm_clicked = True
                return
            # If the desired pot-based size fits our stack but the game still
            # disabled it, the reason is usually a minimum-raise rule, not our
            # remaining stack.  In that case the safe action is the default
            # minimum raise rather than jumping to ALL IN.
            fraction = {"1/2底池": 0.5, "全底池": 1.0, "2倍底池": 2.0}
            ctx = self.last_raise_context or {}
            pot_for_cap = ctx.get("pot")
            my_stack_for_cap = ctx.get("my_stack")
            call_for_cap = float(ctx.get("call") or 0.0)
            desired_enabled = desired in panel.presets and panel.enabled.get(desired, True)
            if (
                desired in fraction
                and pot_for_cap
                and my_stack_for_cap is not None
                and not desired_enabled
            ):
                available = max(0.0, float(my_stack_for_cap) - call_for_cap)
                if fraction[desired] * float(pot_for_cap) <= available * 1.05:
                    target = panel.target_amount
                    max_amount = panel.max_amount
                    if target and target > 0 and (max_amount is None or target <= max_amount * 1.001):
                        self._log(
                            logging.INFO,
                            "desired size %s is disabled below the min-raise; using the default minimum raise (%s)",
                            desired,
                            f"{target:,.0f}",
                        )
                        self.bet_chosen = "default"
                        self.bet_initial_target = target
                        self.bet_max_amount = max_amount
                        self._click_item(panel.confirm, width, height, "confirm default minimum raise")
                        self.bet_phase = 2
                        self.bet_confirm_click_at = now
                        self.panel_acted_at = now
                        self.panel_confirm_clicked = True
                        return
            preset_item = panel.best_preset(desired)
            if preset_item is None:
                self._log(logging.WARNING, "no enabled bet preset available (wanted %s); falling back", desired)
                self._fallback_from_panel(bar, items, width, height, now, "no enabled preset")
                return
            chosen_label = next((k for k, v in panel.presets.items() if v is preset_item), None)
            if chosen_label and chosen_label != desired:
                self._log(logging.INFO, "bet preset %s unavailable/disabled; using %s", desired, chosen_label)
            self.bet_initial_target = panel.target_amount
            self.bet_max_amount = panel.max_amount
            self.bet_chosen = chosen_label
            self._click_item(preset_item, width, height, f"bet preset {chosen_label}")
            self.bet_phase = 1
            self.bet_preset_click_at = now
            self.panel_preset_clicked = True
            self.panel_acted_at = now
            return

        if self.bet_phase == 1:
            if panel.confirm is None:
                if now - self.bet_preset_click_at > 1.2:
                    self._fallback_from_panel(bar, items, width, height, now, "confirm missing after preset")
                return
            target = panel.target_amount
            max_amount = panel.max_amount if panel.max_amount is not None else self.bet_max_amount
            if target is None:
                if now - self.bet_preset_click_at < 1.0:
                    return
                if self.bet_chosen == "ALL IN" and max_amount is not None:
                    # After ALL IN the target header may be blank or OCR may
                    # miss it.  The ALL IN button already selected the maximum,
                    # so use the parsed maximum instead of downgrading to call.
                    target = max_amount
                    self._log(
                        logging.INFO,
                        "ALL IN target missing; using panel max amount %s",
                        f"{max_amount:,.0f}",
                    )
                elif self.bet_chosen == "ALL IN" and panel.confirm is not None:
                    # Never turn an intended ALL IN into a call just because the
                    # target text was unreadable; confirm the selected all-in
                    # sizing panel (the ALL IN button was already clicked).
                    self._log(
                        logging.WARNING,
                        "ALL IN target unreadable; confirming selected ALL IN panel",
                    )
                    self._click_item(panel.confirm, width, height, "confirm ALL IN without target")
                    self.bet_confirm_click_at = now
                    self.bet_phase = 2
                    self.panel_acted_at = now
                    self.panel_confirm_clicked = True
                    self.hero_allin = True
                    self.bet_last_target = None
                    return
                else:
                    self._log(logging.WARNING, "bet panel target amount missing after choosing %s", self.bet_chosen)
                    self._fallback_from_panel(bar, items, width, height, now, "target missing")
                    return
            self.bet_last_target = target
            valid = target > 0
            if max_amount is not None and target > max_amount * 1.001:
                valid = False
            if self.bet_chosen == "ALL IN" and max_amount is not None and target < max_amount * 0.9:
                # allow the UI a moment to update the header
                if now - self.bet_preset_click_at < 0.9:
                    return
                valid = False
            if not valid:
                allin = panel.presets.get("ALL IN")
                if (
                    allin is not None
                    and panel.enabled.get("ALL IN", True)
                    and self.bet_chosen != "ALL IN"
                ):
                    self._log(
                        logging.WARNING,
                        "preset %s produced invalid target %s (max %s); retrying ALL IN",
                        self.bet_chosen,
                        target,
                        max_amount,
                    )
                    self.bet_initial_target = panel.target_amount
                    self.bet_max_amount = panel.max_amount or self.bet_max_amount
                    self.bet_chosen = "ALL IN"
                    self._click_item(allin, width, height, "bet preset ALL IN")
                    self.bet_preset_click_at = now
                    self.bet_phase = 1
                    return
                self._log(logging.WARNING, "bet preset %s produced invalid target %s", self.bet_chosen, target)
                self._fallback_from_panel(bar, items, width, height, now, "invalid target")
                return
            self._click_item(panel.confirm, width, height, "confirm bet")
            self.bet_confirm_click_at = now
            self.bet_phase = 2
            self.panel_acted_at = now
            self.panel_confirm_clicked = True
            ctx = self.last_raise_context or {}
            my_stack_before_raise = ctx.get("my_stack")
            if self.bet_chosen == "ALL IN" or (
                my_stack_before_raise is not None and target >= my_stack_before_raise - 1
            ):
                self.hero_allin = True
            self._log(
                logging.INFO,
                "bet panel confirmed: preset=%s target=%s max=%s stack=%s",
                self.bet_chosen,
                f"{target:,.0f}",
                f"{max_amount:,.0f}" if max_amount is not None else "?",
                f"{self.bet_max_amount:,.0f}" if self.bet_max_amount is not None else "?",
            )
            return

        if self.bet_phase == 2:
            if now - self.bet_confirm_click_at < 1.0:
                return
            if panel.confirm is not None and self.panel_click_index < 2:
                self.panel_click_index += 1
                self._log(logging.WARNING, "bet panel still open after confirm; retrying confirm")
                self._click_item(panel.confirm, width, height, "confirm bet retry")
                self.bet_confirm_click_at = now
                self.panel_acted_at = now
                return
            self._fallback_from_panel(bar, items, width, height, now, "panel did not close")
            return

    def _fallback_from_panel(self, bar, items, width, height, now, reason: str):
        """Leave an invalid sizing panel by taking a safe check/call or fold."""
        if now - self.bet_fallback_at < 1.2:
            return
        self._log(logging.WARNING, "leaving bet panel via safe action: %s", reason)
        if bar is not None and bar.call is not None:
            self._click_item(bar.call, width, height, "panel fallback check/call")
            self.last_action_desc = "panel fallback check/call"
        elif bar is not None and bar.fold is not None:
            self._click_item(bar.fold, width, height, "panel fallback fold")
            self.last_action_desc = "panel fallback fold"
        else:
            # Last resort: confirm whatever is selected.
            panel = parse_bet_panel(items, width, height)
            if panel.confirm is not None:
                self._click_item(panel.confirm, width, height, "panel last-resort confirm")
                self.last_action_desc = "panel last-resort confirm"
            else:
                return
        self.pending_raise = None
        self._reset_bet_flow()
        self.bet_fallback_at = now
        self.panel_acted_at = now
        self.acted_at = now
        self.turn_clicks += 1
        self.acted_this_hand = True

    # ----------------------------------------------------------- overlays/chat
    def _close_overlay(self, width, height):
        nx, ny = self.clicker.jitter_inside_button(
            CLOSE_OVERLAY_POINT.x0, CLOSE_OVERLAY_POINT.y0, CLOSE_OVERLAY_POINT.x1, CLOSE_OVERLAY_POINT.y1
        )
        self.mirror.click_norm(nx, ny)
        self.clicker.record(nx, ny)

    def _do_social(self, kind: str, frame, width: int, height: int):
        self.social_in_progress = True
        self._save_debug(frame, "pre_social")
        try:
            if kind == "chat":
                self._click_rect(CHAT_BUTTON, "open chat")
            else:
                self._click_rect(SELF_AVATAR, "open emote")
            time.sleep(0.35)
            frame = self.mirror.grab()
            h, w = frame.shape[:2]
            items = self.ocr.recognize_frame(frame, w, h)
            state = classify(items, w, h)
            self._save_debug(frame, f"social_{kind}_panel")
            if kind == "chat" and state == STATE_CHAT:
                item = self._pick_chat_phrase(items, w, h)
                if item is None:
                    self._log(logging.WARNING, "chat panel opened but no phrase button found")
                    self._close_overlay(w, h)
                    self.next_social_retry_at = time.monotonic() + 10.0
                    return
                self._click_item(item, w, h, f"chat phrase {compact(item.text)}")
                phrase = compact(item.text)
                time.sleep(0.18)
                self._close_overlay(w, h)
                self.social.mark_done("chat")
                self._log(logging.INFO, "sent random chat phrase: %s", phrase)
            elif kind == "emote" and state == STATE_EMOTE:
                pick = self._pick_emote(items, w, h)
                if pick is None:
                    self._log(logging.WARNING, "emote panel opened but no emote found")
                    self._close_overlay(w, h)
                    self.next_social_retry_at = time.monotonic() + 10.0
                    return
                label, item = pick
                # The emoji face is above its text label; tapping the text
                # does not trigger the emote.
                face_cx = item.cx / w
                face_cy = item.cy / h - 0.080
                face_rect = PxRect(face_cx - 0.014, face_cy - 0.032, face_cx + 0.014, face_cy + 0.032)
                self._click_rect(face_rect, f"emote face {label}")
                time.sleep(0.22)
                self._save_debug(frame, f"after_emote_{label}")
                self._close_overlay(w, h)
                if self.debug:
                    time.sleep(0.35)
                    f2 = self.mirror.grab()
                    self._save_debug(f2, f"emote_sent_{label}")
                self.social.mark_done("emote")
                self._log(logging.INFO, "sent random emote: %s", label)
            else:
                self._log(
                    logging.WARNING,
                    "social open failed (kind=%s state=%s); closing if needed",
                    kind,
                    state,
                )
                self.next_social_retry_at = time.monotonic() + 10.0
                if state in (STATE_CHAT, STATE_EMOTE):
                    self._close_overlay(w, h)
        finally:
            self.social_in_progress = False

    def _pick_chat_phrase(self, items, width, height):
        known = [compact(p) for p in SocialManager.PHRASES]
        candidates = []
        for it in items:
            t = compact(it.text)
            for p in known:
                p2 = p.rstrip("？！?!")
                if p2 and p2 in t:
                    # phrase buttons live on the left side of the chat panel
                    if it.cx < 0.34 * width and it.cy > 0.18 * height:
                        candidates.append((it.cx, it))
                    break
        if candidates:
            candidates.sort(key=lambda x: x[0])
            # prefer leftmost column (the quick phrase list)
            return self.rng.choice(candidates)[1]
        fallback = [
            it for it in items
            if it.cx < 0.26 * width and 0.18 * height < it.cy < 0.9 * height
            and ("！" in compact(it.text) or "？" in compact(it.text))
            and len(compact(it.text)) <= 16
        ]
        if fallback:
            return self.rng.choice(fallback)
        return None

    def _pick_emote(self, items, width, height):
        for label in self.rng.sample(SocialManager.EMOTES, len(SocialManager.EMOTES)):
            item = self._find_item(items, [label])
            if item is not None:
                return label, item
        return None

    # -------------------------------------------------------------- navigation
    def _handle_lobby(self, items, width, height, now):
        self.ui_goal = None
        self._clear_nav_state()
        item = self._find_item(items, ["選擇牌桌"], x0=0.38, x1=0.60, y0=0.65, y1=0.80, width=width, height=height)
        if item is None:
            if now - self._last_unknown_log > 5.0:
                self._last_unknown_log = now
                self._log(logging.WARNING, "lobby: no 選擇牌桌 button found; OCR=%s", joined_text(items)[:240])
            return
        # Give the level dialog time to appear before retrying; a short retry
        # could land on the newly opened dialog and toggle one of its options.
        if now - self.lobby_click_at < 5.0:
            return
        self._click_item(item, width, height, "lobby select table")
        self.lobby_click_at = now

    def _clear_nav_state(self):
        self.level_click_at = 0.0
        self.level_click_value = None
        self.level_click_count = 0
        self.level_last_value = None
        self.start_click_at = 0.0

    def _handle_level(self, items, width, height, now):
        self.ui_goal = None
        blind = parse_blind(items, width, height)
        if blind is None:
            if now - self._last_unknown_log > 4.0:
                self._last_unknown_log = now
                self._log(logging.WARNING, "level dialog: could not read blind; OCR=%s", joined_text(items)[:240])
            return
        buyin = parse_buyin_range(items, width, height)
        if buyin is not None:
            lo, hi, raw = buyin
            self.buyin_min = lo
            self.buyin_max = hi
            self.buyin_amount = hi
            key = (lo, hi)
            if key != self._last_buyin_logged:
                self._last_buyin_logged = key
                self._log(
                    logging.INFO,
                    "level dialog buy-in range %s (min=%s max=%s); auto-buy-in assumed max, "
                    "switch threshold=%s",
                    raw,
                    f"{lo:,.0f}",
                    f"{hi:,.0f}",
                    f"{hi * self.switch_buyin_multiple:,.0f}",
                )
        small, big, raw = blind
        if abs(big - self.level_bb) < 1e-6:
            if now - self.start_click_at < 3.0:
                return
            start = self._find_item(items, ["開始遊戲"], x0=0.35, x1=0.65, y0=0.65, y1=0.85, width=width, height=height)
            if start is None:
                self._log(logging.WARNING, "level dialog: start button not found")
                return
            self._click_item(start, width, height, "start game")
            self.start_click_at = now
            self.level_click_at = 0.0
            self._log(logging.INFO, "level %s selected; starting game", raw)
            return
        # Adjust the blind one step at a time.
        if self.level_click_at and now - self.level_click_at < 1.8:
            if self.level_click_value is not None and abs(big - self.level_click_value) < 1e-6:
                return  # wait for the UI to update
        if self.level_click_count >= MAX_LEVEL_CLICKS:
            self._log(logging.ERROR, "unable to reach blind %s (currently %s) after %d clicks", self.level_bb, raw, self.level_click_count)
            self.done = True
            return
        want_bigger = self.level_bb > big
        rect = LEVEL_PLUS if want_bigger else LEVEL_MINUS
        self._click_rect(rect, "blind +" if want_bigger else "blind -")
        self.level_click_at = now
        self.level_click_value = big
        self.level_last_value = big
        self.level_click_count += 1

    def _handle_seat(self, items, frame, width, height, now):
        if self.hand_count >= self.goal_hands:
            return
        if self.ui_goal in ("switch", "switching"):
            # "切換牌桌" may land at a new empty table and ask us to take a
            # seat.  The switch itself is complete once we are at this prompt;
            # allow the normal seat-joining flow to continue.
            self._log(logging.INFO, "table switch completed; joining new table seat")
            self.ui_goal = None
        text = joined_text(items)
        if any(s in text for s in ("已滿", "已满", "牌桌已滿", "full")):
            self._log(logging.WARNING, "table is full; switching tables")
            self._start_switch(width, height, now)
            return
        if self.seat_prompt_since is None:
            self.seat_prompt_since = now
        if now - self.seat_last_click_at >= 2.4 and self.seat_click_count < 2:
            self._click_rect(SEAT_BUTTON, "join seat")
            self.seat_click_count += 1
            self.seat_last_click_at = now
            self._save_debug(frame, "seat_prompt")
        # Give the game a couple of seconds to process a join; if the prompt
        # remains, the table is full and we switch.
        if now - self.seat_prompt_since > 8.0 or (self.seat_click_count >= 2 and now - self.seat_last_click_at > 3.0):
            self._log(logging.WARNING, "could not join seat; switching tables")
            self._start_switch(width, height, now)

    def _should_switch_tables(self) -> bool:
        if self.exiting or self.ui_goal:
            return False
        if self.hand_count <= 0 or self.hand_count >= self.goal_hands:
            return False
        if self.hand_count - self.last_switch_hand < self.switch_interval:
            return False
        if not self.buyin_amount or self.buyin_amount <= 0:
            return False
        hero_stack = self.history.last_hero_stack()
        if hero_stack is None:
            return False
        threshold = self.buyin_amount * self.switch_buyin_multiple
        return hero_stack < threshold

    def _start_periodic_table_switch(self, width, height, now):
        if not self._should_switch_tables():
            return
        hero_stack = self.history.last_hero_stack()
        threshold = self.buyin_amount * self.switch_buyin_multiple
        self._log(
            logging.INFO,
            "periodic table switch: hands_since_switch=%d (interval=%d), "
            "hero_stack=%s < threshold=%s (buy_in=%s x %.1f)",
            self.hand_count - self.last_switch_hand,
            self.switch_interval,
            f"{hero_stack:,.0f}" if hero_stack is not None else "?",
            f"{threshold:,.0f}",
            f"{self.buyin_amount:,.0f}",
            self.switch_buyin_multiple,
        )
        # Do not re-trigger during the switch itself or immediately after it.
        self.last_switch_hand = self.hand_count
        self.switch_interval = self.rng.randint(
            self.switch_min_hands, self.switch_max_hands
        )
        self._start_switch(width, height, now)

    def _start_switch(self, width, height, now):
        if self.ui_goal in ("switch", "switching"):
            return
        self.switch_attempts += 1
        if self.switch_attempts > 6:
            self._log(logging.ERROR, "too many table switch attempts; stopping")
            self.done = True
            return
        self.ui_goal = "switch"
        self.seat_prompt_since = None
        self.seat_click_count = 0
        self.seat_last_click_at = 0.0
        self._log(logging.INFO, "opening table menu to switch tables (attempt %d)", self.switch_attempts)
        self._click_rect(BACK_BUTTON, "open menu for table switch")
        self.nav_last_click_at = now

    def _handle_back(self, items, width, height, now):
        if now - self.menu_click_at < 1.2:
            return
        if self.ui_goal == "exit":
            item = self._find_item(items, ["返回大廳"])
            if item is not None:
                self._click_item(item, width, height, "menu return lobby")
                self.menu_click_at = now
            return
        if self.ui_goal in ("switch", "switching"):
            item = self._find_item(items, ["切換牌桌"])
            if item is not None:
                self._click_item(item, width, height, "switch table")
                self.menu_click_at = now
                self.ui_goal = "switching"
                self.ui_switched_at = now
            else:
                self._log(logging.WARNING, "table menu opened but 切換牌桌 not found")
            return
        # Unexpectedly open side menu: close it by tapping an inert table area.
        self._log(logging.WARNING, "back menu visible without a goal; closing")
        self._click_rect(CLOSE_OVERLAY_POINT, "close table menu")
        self.menu_click_at = now

    def _handle_leave(self, items, width, height, now):
        if now - self.menu_click_at < 1.2:
            return
        if self.ui_goal in ("exit",):
            item = self._find_item(items, ["返回大廳"])
            if item is not None:
                self._click_item(item, width, height, "confirm return lobby")
                self.menu_click_at = now
            return
        if self.ui_goal in ("switch", "switching"):
            # Switching tables normally does not ask the leave-confirmation
            # question. If it does, accept leaving to the lobby and the normal
            # lobby flow will pick a new table.
            item = self._find_item(items, ["返回大廳"])
            if item is not None:
                self._click_item(item, width, height, "leave table to lobby for switch")
                self.ui_goal = None
                self.menu_click_at = now
            return
        # Unexpected confirmation: choose to continue playing.
        item = self._find_item(items, ["繼續遊戲"])
        if item is not None:
            self._click_item(item, width, height, "continue game")
            self.menu_click_at = now

    def _handle_confirm(self, items, width, height, now):
        if now - self.menu_click_at < 1.2:
            return
        item = self._find_item(items, ["確認", "確定"])
        if item is not None:
            self._click_item(item, width, height, "confirm dialog")
            self.menu_click_at = now
        else:
            self._log(logging.WARNING, "confirm dialog without confirm button")

    def _begin_exit(self, state, items, width, height, now):
        if self.exiting:
            return
        if getattr(self, "history", None) is not None:
            self.history.end_hand(
                board=self.current_board,
                positions=self.hand_positions,
                reason="exit",
            )
        self.exiting = True
        self.exit_started_at = now
        self.ui_goal = "exit"
        self._log(logging.INFO, "hand target reached (%d/%d); leaving the table", self.hand_count, self.goal_hands)
        self._handle_exit_state(state, items, width, height, now)

    def _handle_exit_state(self, state, items, width, height, now):
        if now - self.exit_started_at > EXIT_TIMEOUT:
            self._log(logging.WARNING, "timed out while returning to lobby; stopping anyway")
            self.done = True
            return
        if state == STATE_LOBBY:
            self._log(logging.INFO, "returned to lobby; run complete")
            self.done = True
            return
        if state == STATE_LEVEL:
            # Returning from a switched table can land on the selection dialog
            # instead of the lobby.  Close it so the run can finish.
            if now - self.menu_click_at > 1.2:
                self._log(logging.INFO, "exit: closing level dialog")
                self._click_rect(LEVEL_CLOSE, "exit: close level dialog")
                self.menu_click_at = now
            return
        if state == STATE_BACK:
            if now - self.menu_click_at < 1.2:
                return
            item = self._find_item(items, ["返回大廳"])
            if item is not None:
                self._click_item(item, width, height, "exit: menu return lobby")
                self.menu_click_at = now
            return
        if state == STATE_LEAVE:
            if now - self.menu_click_at < 1.2:
                return
            item = self._find_item(items, ["返回大廳"])
            if item is not None:
                self._click_item(item, width, height, "exit: confirm return lobby")
                self.menu_click_at = now
            return
        # In game / waiting / seat prompt / unknown: open the menu.
        if now - self.nav_last_click_at > 1.5:
            self._click_rect(BACK_BUTTON, "exit: open menu")
            self.nav_last_click_at = now

    # ------------------------------------------------------------------ clicks
    def _idle_delay(self) -> float:
        """Return a human-like, non-metronomic delay until the next idle click.

        Most gaps are short-ish, with occasional long pauses.  This avoids the
        old fixed 10-18s cadence and makes idle clicks less noticeable.
        """
        roll = self.rng.random()
        if roll < 0.70:
            return self.rng.uniform(12.0, 24.0)
        if roll < 0.92:
            return self.rng.uniform(28.0, 48.0)
        return self.rng.uniform(60.0, 120.0)

    def _idle_click(self, width, height, now):
        if not self.at_table or self.hand_count == 0:
            self.next_idle_at = None
            return
        point = self.clicker.pick_idle_point(SAFE_IDLE_RECTS)
        if point is None:
            self.next_idle_at = now + self._idle_delay()
            return
        nx, ny = point
        before = self.clicker.entropy()
        nx, ny = min(max(nx, 0.01), 0.99), min(max(ny, 0.01), 0.99)
        if self.dry_run:
            self._log(logging.INFO, "DRY-RUN idle click at (%.3f, %.3f)", nx, ny)
        else:
            self.mirror.click_norm(nx, ny)
        self.clicker.record(nx, ny)
        after = self.clicker.entropy()
        self._log(
            logging.INFO,
            "idle click (%.3f, %.3f) spatial entropy %.3f -> %.3f bits (clicks=%d)",
            nx,
            ny,
            before,
            after,
            self.clicker.total,
        )
        self.next_idle_at = now + self._idle_delay()
