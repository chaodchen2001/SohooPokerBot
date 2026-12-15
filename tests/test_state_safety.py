from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sohoo.bot import Bot
from sohoo.decision import Decision
from sohoo.positions import HERO_SEAT, SEAT_ORDER, SeatState, TablePositions
from sohoo.screen import ActionBar, TextItem


def make_bar(kind="check", amount=0.0):
    return ActionBar(
        fold=None,
        call=None,
        call_kind=kind,
        call_amount=amount,
        raise_btn=None,
        raise_is_allin=False,
        bottom_text="",
    )


def make_positions():
    positions = {
        "BL": "BB",
        "BR": "SB",
        "L": "UTG",
        "TL": "HJ",
        "TR": "CO",
        "R": "BTN",
    }
    stacks = {
        "BL": 11_505_000,
        "BR": 11_204_325,
        "L": 17_955_000,
        "TL": 11_505_000,
        "TR": 6_810_000,
        "R": 47_310_000,
    }
    seats = {
        seat: SeatState(
            seat=seat,
            occupied=True,
            stack=float(stacks[seat]),
            position=positions[seat],
            is_hero=(seat == HERO_SEAT),
        )
        for seat in SEAT_ORDER
    }
    return TablePositions(
        seats=seats,
        dealer_seat="R",
        sb_seat="BR",
        bb_seat="BL",
        my_position="BB",
        live_players=6,
        live_opponents=5,
    )


class StateSafetyTests(unittest.TestCase):
    def test_free_check_overrides_ai_fold(self):
        bot = Bot.__new__(Bot)
        bot._log = MagicMock()
        decision = Decision("fold")
        bar = make_bar("check", 0.0)
        bar.call = TextItem("過牌", 0.99, 1, 1, 2, 2)
        result = bot._clamp_decision(decision, bar, 0.0)
        self.assertEqual(result.action, "check_call")
        self.assertIsNone(result.preset)
        self.assertIn("free check", result.reason)
        bot._log.assert_called()

    def test_check_intent_without_check_still_folds(self):
        bot = Bot.__new__(Bot)
        bot._log = MagicMock()
        decision = Decision("check_call")
        bar = make_bar("call_allin", 10_000)
        result = bot._clamp_decision(decision, bar, 0.0)
        self.assertEqual(result.action, "fold")

    def test_sync_live_positions_uses_folds_stacks_and_current_labels(self):
        positions = make_positions()
        positions.seats["TR"].label = "下注"  # stale label from a previous street
        snapshot = {
            "BL": {"folded": False, "allin": False, "stack": 3_555_000, "last_action": ""},
            "BR": {"folded": True, "allin": False, "stack": 11_204_325, "last_action": "棄牌"},
            "L": {"folded": True, "allin": False, "stack": 17_955_000, "last_action": "棄牌"},
            "TL": {"folded": True, "allin": False, "stack": 11_505_000, "last_action": "棄牌"},
            "TR": {"folded": False, "allin": False, "stack": 6_810_000, "last_action": ""},
            "R": {"folded": True, "allin": False, "stack": 47_310_000, "last_action": "棄牌"},
        }

        class FakeHistory:
            def current_seat_state(self):
                return snapshot

        bot = Bot.__new__(Bot)
        bot.history = FakeHistory()
        bot._sync_live_positions(positions)
        self.assertEqual(positions.seats["BR"].folded, True)
        self.assertEqual(positions.seats["TL"].folded, True)
        self.assertEqual(positions.live_opponents, 1)
        self.assertEqual(positions.live_players, 2)
        self.assertAlmostEqual(positions.effective_stack, 3_555_000)
        self.assertEqual(positions.postflop_order, [HERO_SEAT, "TR"])
        self.assertEqual(positions.late_ratio_postflop, 0.0)
        self.assertEqual(positions.seats["TR"].label, "")
        self.assertAlmostEqual(positions.seats["BL"].stack, 3_555_000)

    def test_allin_target_missing_uses_max_and_confirms(self):
        bot = Bot.__new__(Bot)
        bot.turn_deadline = None
        bot.bet_phase = 1
        bot.bet_chosen = "ALL IN"
        bot.bet_preset_click_at = time.monotonic() - 2.0
        bot.bet_max_amount = 7_180_000
        bot.bet_initial_target = None
        bot.bet_last_target = None
        bot.bet_confirm_click_at = 0.0
        bot.bet_fallback_at = 0.0
        bot.panel_acted_at = 0.0
        bot.panel_confirm_clicked = False
        bot.hero_allin = False
        bot.last_raise_context = {"my_stack": 7_180_000}
        bot.panel_click_index = 0
        bot.pending_raise = None
        bot.bet_phase = 1
        bot._log = MagicMock()
        bot._click_item = MagicMock()
        bot._fallback_from_panel = MagicMock()
        panel = SimpleNamespace(
            confirm=TextItem("確認", 0.99, 900, 500, 1000, 530),
            target_amount=None,
            max_amount=7_180_000,
            presets={},
            enabled={},
            header_text=None,
            target_text=None,
        )
        bar = make_bar("check", 0.0)
        with patch("sohoo.bot.parse_bet_panel", return_value=panel), patch(
            "sohoo.bot.parse_action_bar", return_value=bar
        ):
            bot._handle_bet_panel([], None, 1324, 688, time.monotonic())
        bot._fallback_from_panel.assert_not_called()
        bot._click_item.assert_called_once()
        self.assertEqual(bot.bet_phase, 2)
        self.assertTrue(bot.hero_allin)
        self.assertEqual(bot.bet_last_target, 7_180_000)


if __name__ == "__main__":
    unittest.main()
