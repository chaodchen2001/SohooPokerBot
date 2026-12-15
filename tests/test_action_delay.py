from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from sohoo.decision import Decision
from sohoo.screen import ActionBar


def make_bar(kind="call", amount=0.0, raise_is_allin=False):
    return ActionBar(
        fold=None,
        call=None,
        call_kind=kind,
        call_amount=amount,
        raise_btn=None,
        raise_is_allin=raise_is_allin,
        bottom_text="",
    )


class ActionDelayTests(unittest.TestCase):
    def setUp(self):
        from sohoo.bot import Bot

        self.bot = Bot.__new__(Bot)
        self.bot.action_delay_min = 1.0
        self.bot.action_delay_max = 4.0
        self.bot.action_delay_applied = False
        self.bot.turn_deadline = None

    def test_fold_and_check_use_minimum(self):
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("fold"), make_bar("check", None), 100_000, 2_000_000
            ),
            1.0,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("check", None), 100_000, 2_000_000
            ),
            1.0,
        )

    def test_call_delay_scales_with_stack_share(self):
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("call", 20_000), 50_000, 2_000_000
            ),
            1.03,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("call", 1_000_000), 50_000, 2_000_000
            ),
            2.5,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("call", 2_000_000), 50_000, 2_000_000
            ),
            4.0,
        )

    def test_allin_call_or_raise_uses_maximum(self):
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("call_allin", 2_000_000), 50_000, 2_000_000
            ),
            4.0,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("raise", "ALL IN"), make_bar("call", 0.0), 50_000, 2_000_000
            ),
            4.0,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("raise", "1/2底池"),
                make_bar("call", 0.0, raise_is_allin=True),
                50_000,
                2_000_000,
            ),
            4.0,
        )

    def test_raise_risk_uses_pot_preset_and_caps_at_stack(self):
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("raise", "全底池"),
                make_bar("call", 500_000),
                1_000_000,
                2_000_000,
            ),
            3.25,
        )
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("raise", "2倍底池"),
                make_bar("call", 500_000),
                2_000_000,
                2_000_000,
            ),
            4.0,
        )

    def test_missing_stack_falls_back_to_minimum(self):
        self.assertAlmostEqual(
            self.bot._strategy_delay_seconds(
                Decision("check_call"), make_bar("call", 100_000), 50_000, None
            ),
            1.0,
        )

    def test_delay_is_applied_once_per_turn(self):
        self.bot.action_delay_applied = False
        self.bot.turn_deadline = None
        now = time.monotonic()
        with patch("sohoo.bot.time.sleep") as sleep:
            self.bot._apply_action_delay(
                Decision("fold"), make_bar("check", None), 0, 2_000_000, now
            )
            self.bot._apply_action_delay(
                Decision("fold"), make_bar("check", None), 0, 2_000_000, now
            )
        sleep.assert_called_once_with(1.0)

    def test_delay_is_capped_by_turn_budget(self):
        self.bot.action_delay_applied = False
        now = time.monotonic()
        self.bot.turn_deadline = now + 2.0
        with patch("sohoo.bot.time.sleep") as sleep:
            self.bot._apply_action_delay(
                Decision("check_call"),
                make_bar("call_allin", 2_000_000),
                0,
                2_000_000,
                now,
            )
        # Reserve 1.2s for the click, leaving 0.8s of the 2s budget.
        self.assertAlmostEqual(sleep.call_args[0][0], 0.8, places=2)


if __name__ == "__main__":
    unittest.main()
