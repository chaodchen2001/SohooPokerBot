from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from sohoo.decision import PRESETS
from sohoo.ocr import TextItem
from sohoo.positions import SEAT_ORDER, SeatState, TablePositions
from sohoo.screen import ActionBar


class IntegrationTests(unittest.TestCase):
    def test_cli_defaults_to_ai_only(self):
        from sohoo.cli import build_parser

        args = build_parser().parse_args(["-l", "20k", "-h", "2"])
        self.assertEqual(args.decision, "ai")
        # v0.4: AI values can come from the web settings database; CLI flags
        # are overrides and therefore default to None.
        self.assertIsNone(args.ai_api_key_env)
        self.assertIsNone(args.ai_model)
        self.assertIsNone(args.ai_max_tokens)
        self.assertIsNone(args.ai_provider)
        self.assertFalse(hasattr(args, "no_ai_fallback"))
        self.assertFalse(hasattr(args, "aggression"))

    def test_cli_ai_flags(self):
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
            ]
        )
        self.assertEqual(args.decision, "ai")
        self.assertEqual(args.ai_api_key_env, "TEST_DS_KEY")
        self.assertEqual(args.ai_model, "deepseek-reasoner")
        self.assertEqual(args.ai_timeout, 6.0)

    def test_cli_rejects_removed_open_spiel_backend(self):
        from sohoo.cli import build_parser

        with self.assertRaises(SystemExit):
            build_parser().parse_args(["-l", "20k", "-h", "2", "--decision", "open_spiel"])

    def test_cli_requires_api_key_before_touching_device(self):
        from sohoo.cli import main

        env = dict(os.environ)
        env.pop("MY_DS_APIKEY", None)
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, env, clear=True):
                with patch("sohoo.cli.setup_logging", return_value="/tmp/sohoo-test.log"):
                    with patch("sohoo.cli.Bot") as bot_cls:
                        rc = main(
                            ["-l", "20k", "-h", "1", "--db", os.path.join(directory, "test.db")]
                        )
                        self.assertEqual(rc, 2)
                        bot_cls.assert_not_called()

    def test_cli_uses_saved_web_settings_on_next_start(self):
        from sohoo.cli import main
        from sohoo.db import SohoDB

        with tempfile.TemporaryDirectory() as directory:
            db_path = os.path.join(directory, "test.db")
            with SohoDB(db_path) as db:
                db.set_setting("provider", "qwen")
                db.set_setting("api_key_qwen", "sk-from-web")
                db.set_setting("model_qwen", "qwen-plus")
                db.set_setting("thinking", "1")
                db.set_setting("timeout", "7.5")
                db.set_setting("max_tokens", "300")
            env = dict(os.environ)
            env.pop("MY_DS_APIKEY", None)
            env.pop("DASHSCOPE_API_KEY", None)
            with patch.dict(os.environ, env, clear=True):
                with patch("sohoo.cli.setup_logging", return_value="/tmp/sohoo-test.log"):
                    with patch("sohoo.cli.Bot") as bot_cls:
                        bot_cls.return_value.run.return_value = True
                        rc = main(["-l", "20k", "-h", "1", "--db", db_path])
                        self.assertEqual(rc, 0)
                        config = bot_cls.call_args.kwargs["ai_config"]
                        self.assertEqual(config.provider, "qwen")
                        self.assertEqual(config.model, "qwen-plus")
                        self.assertEqual(config.api_key(), "sk-from-web")
                        self.assertEqual(config.timeout, 7.5)
                        self.assertEqual(config.max_tokens, 300)
                        self.assertTrue(config.thinking)

    def test_decision_is_minimal(self):
        from sohoo.decision import Decision

        decision = Decision("fold")
        self.assertEqual(decision.action, "fold")
        self.assertIsNone(decision.preset)
        self.assertEqual(decision.reason, "")

    def test_seat_prompt_is_not_misclassified_as_level_dialog(self):
        from sohoo.ocr import TextItem
        from sohoo.screen import STATE_LEVEL, STATE_SEAT, classify

        seat_items = [
            TextItem("常規桌", 0.99, 500, 150, 800, 180),
            TextItem("盲注 10K/20K", 0.99, 500, 190, 800, 220),
            TextItem("請等待下一局開始", 0.99, 500, 230, 800, 260),
            TextItem("點擊座位按鈕立即加入遊戲。", 0.99, 400, 600, 1000, 640),
        ]
        self.assertEqual(classify(seat_items, 1324, 688), STATE_SEAT)
        level_items = [
            TextItem("盲注 10K/20K", 0.99, 300, 100, 600, 130),
            TextItem("最小/最大 買入", 0.99, 700, 100, 900, 130),
            TextItem("開始遊戲", 0.99, 500, 400, 700, 440),
        ]
        self.assertEqual(classify(level_items, 1324, 688), STATE_LEVEL)
        lobby_items = [
            TextItem("盲注 500K/1M", 0.99, 300, 300, 500, 330),
            TextItem("立即買入", 0.99, 900, 450, 1100, 490),
            TextItem("立即開始", 0.99, 300, 450, 500, 490),
            TextItem("選擇牌桌", 0.99, 500, 450, 700, 490),
        ]
        from sohoo.screen import STATE_LOBBY

        self.assertEqual(classify(lobby_items, 1324, 688), STATE_LOBBY)

    def test_parse_bet_panel_reads_max_amount(self):
        from sohoo.screen import parse_bet_panel

        items = [
            TextItem("加注到", 0.99, 1000, 120, 1100, 140),
            TextItem("1,740,000", 0.99, 1000, 150, 1100, 170),
            TextItem("7.18M", 0.99, 1120, 190, 1160, 210),
            TextItem("確認", 0.99, 900, 500, 1000, 530),
        ]
        panel = parse_bet_panel(items, 1324, 688, None)
        self.assertEqual(panel.target_amount, 1_740_000)
        self.assertEqual(panel.max_amount, 7_180_000)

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
        self.assertEqual(table["action_history"], [])
        self.assertEqual(table["available_actions"], ["fold", "call", "raise"])
        self.assertEqual(table["call_kind"], "call")
        self.assertFalse(table["call_is_allin"])
        self.assertEqual(table["allowed_presets"], list(PRESETS))
        self.assertEqual(len(table["players"]), 3)
        self.assertEqual(
            next(p for p in table["players"] if p["is_hero"])["stack"], 2000000.0
        )
        self.assertTrue(next(p for p in table["players"] if p["seat"] == "L")["folded"])

        path = [
            {
                "seq": 1,
                "street": "preflop",
                "seat": "BR",
                "position": "SB",
                "is_hero": False,
                "action": "call",
                "raw_action": "跟注",
                "amount": 10_000,
                "stack_after": 1_490_000,
                "pot_after": 40_000,
            }
        ]

        class FakeHistory:
            def current_action_path(self):
                return path

        bot.history = FakeHistory()
        table = bot._decision_table(positions, bar)
        self.assertEqual(table["action_history"], path)

    def test_ai_state_includes_action_history(self):
        from sohoo.ai_advisor import AIDecisionAdvisor
        from sohoo.cards import Card

        path = [
            {
                "seq": 1,
                "street": "preflop",
                "seat": "R",
                "position": "UTG",
                "is_hero": False,
                "action": "call",
                "raw_action": "跟注",
                "amount": 750_000,
                "stack_after": 9_625_704,
                "pot_after": 525_000,
            },
            {
                "seq": 2,
                "street": "river",
                "seat": "TL",
                "position": "BB",
                "is_hero": False,
                "action": "bet",
                "raw_action": "下注",
                "amount": 12_000_000,
                "stack_after": 1_905_000,
                "pot_after": 24_070_000,
            },
        ]
        advisor = AIDecisionAdvisor.__new__(AIDecisionAdvisor)
        state = advisor._build_state(
            hero=[Card("J", "d"), Card("K", "s")],
            board=[Card("7", "s"), Card("K", "h"), Card("K", "d"), Card("2", "d"), Card("3", "d")],
            opponents=1,
            call_amount=12_000_000,
            pot=24_070_000,
            can_raise=True,
            raise_is_allin=True,
            after_ratio=1.0,
            position="BTN",
            effective_stack=1_905_000,
            my_stack=12_705_000,
            live_players=2,
            table={"hand_number": 11, "players": [], "action_history": path, "big_blind": 150_000},
        )
        self.assertEqual(state["action_history"], path)
        self.assertEqual(state["board"], ["7s", "Kh", "Kd", "2d", "3d"])
        for removed in ("pot_odds", "share", "opponents", "live_players"):
            self.assertNotIn(removed, state)


if __name__ == "__main__":
    unittest.main()
