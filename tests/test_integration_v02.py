from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from sohoo.ai_advisor import AIConfig
from sohoo.decision import Decision, PRESETS
from sohoo.engines import build_decision_engine
from sohoo.positions import SEAT_ORDER, SeatState, TablePositions
from sohoo.ocr import TextItem
from sohoo.screen import ActionBar


class IntegrationTests(unittest.TestCase):
    def test_cli_parser_defaults_to_open_spiel(self):
        from sohoo.cli import build_parser

        args = build_parser().parse_args(["-l", "20k", "-h", "2"])
        self.assertEqual(args.decision, "open_spiel")
        self.assertEqual(args.ai_api_key_env, "MY_DS_APIKEY")
        self.assertEqual(args.ai_model, "deepseek-chat")
        self.assertFalse(args.no_ai_fallback)

    def test_cli_parser_ai_flags(self):
        from sohoo.cli import build_parser

        args = build_parser().parse_args(
            [
                "-l",
                "20k",
                "-h",
                "2",
                "--decision",
                "ai",
                "--ai-api-key-env",
                "TEST_DS_KEY",
                "--ai-model",
                "deepseek-reasoner",
                "--ai-timeout",
                "6",
                "--no-ai-fallback",
            ]
        )
        self.assertEqual(args.decision, "ai")
        self.assertEqual(args.ai_api_key_env, "TEST_DS_KEY")
        self.assertEqual(args.ai_model, "deepseek-reasoner")
        self.assertEqual(args.ai_timeout, 6.0)
        self.assertTrue(args.no_ai_fallback)

    def test_cli_ai_requires_api_key_before_touching_device(self):
        from sohoo.cli import main

        env = dict(os.environ)
        env.pop("MY_DS_APIKEY", None)
        with patch.dict(os.environ, env, clear=True):
            with patch("sohoo.cli.setup_logging", return_value="/tmp/sohoo-test.log"):
                with patch("sohoo.cli.Bot") as bot_cls:
                    rc = main(["-l", "20k", "-h", "1", "--decision", "ai"])
                    self.assertEqual(rc, 2)
                    bot_cls.assert_not_called()

    def test_factory_open_spiel(self):
        engine = build_decision_engine("open_spiel", 20000)
        self.assertIn("open_spiel", engine.describe())

    def test_factory_ai_with_fallback(self):
        old = os.environ.get("SOHOO_FACTORY_KEY")
        os.environ["SOHOO_FACTORY_KEY"] = "test-key"
        try:
            config = AIConfig(api_key_env="SOHOO_FACTORY_KEY", base_url="http://127.0.0.1:1")
            engine = build_decision_engine("ai", 20000, ai_config=config, ai_fallback=True)
            self.assertIn("ai(", engine.describe())
            self.assertIn("fallback=open_spiel", engine.describe())
        finally:
            if old is None:
                os.environ.pop("SOHOO_FACTORY_KEY", None)
            else:
                os.environ["SOHOO_FACTORY_KEY"] = old

    def test_decision_table_contains_all_players_and_actions(self):
        from sohoo.bot import Bot

        seats = {s: SeatState(seat=s) for s in SEAT_ORDER}
        seats["BL"] = SeatState(
            seat="BL", occupied=True, stack=2000000.0, position="BTN", is_hero=True
        )
        seats["BR"] = SeatState(
            seat="BR", occupied=True, stack=1500000.0, position="SB", label="跟注"
        )
        seats["L"] = SeatState(
            seat="L", occupied=True, stack=1200000.0, position="BB", folded=True, label="棄牌"
        )
        positions = TablePositions(
            seats=seats,
            dealer_seat="BL",
            my_position="BTN",
            live_players=3,
            live_opponents=2,
        )
        item = TextItem("x", 1.0, 0, 0, 1, 1)
        bar = ActionBar(
            fold=item,
            call=item,
            call_kind="call",
            call_amount=20000.0,
            raise_btn=item,
            raise_is_allin=False,
            bottom_text="棄牌 跟注20K 加注",
        )
        bot = Bot.__new__(Bot)
        bot.hand_count = 4
        bot.level_bb = 20000
        table = bot._decision_table(positions, bar)
        self.assertEqual(table["hand_number"], 4)
        self.assertEqual(table["big_blind"], 20000)
        self.assertEqual(table["available_actions"], ["fold", "call", "raise"])
        self.assertEqual(table["call_kind"], "call")
        self.assertFalse(table["call_is_allin"])
        self.assertEqual(table["allowed_presets"], list(PRESETS))
        self.assertEqual(len(table["players"]), 3)
        self.assertEqual(
            next(p for p in table["players"] if p["is_hero"])["stack"], 2000000.0
        )
        self.assertTrue(next(p for p in table["players"] if p["seat"] == "L")["folded"])

    def test_open_spiel_accepts_table_context(self):
        from sohoo.advisor import OpenSpielAdvisor
        from sohoo.cards import Card

        advisor = OpenSpielAdvisor(20000, samples=30, sample_budget=0.2)
        decision = advisor.decide(
            [Card("A", "s"), Card("K", "s")],
            [],
            1,
            0.0,
            pot=60000.0,
            can_raise=True,
            after_ratio=0.5,
            position="CO",
            effective_stack=2000000.0,
            my_stack=2000000.0,
            live_players=2,
            table={"hand_number": 1, "players": []},
        )
        self.assertIsInstance(decision, Decision)
        self.assertIn(decision.action, ("fold", "check_call", "raise"))


if __name__ == "__main__":
    unittest.main()
