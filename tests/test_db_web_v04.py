from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from sohoo.config import resolve_ai_config
from sohoo.db import SohoDB, format_game_level
from sohoo.decision import Decision
from sohoo.providers import effective_model
from sohoo.web import SohooHandler, SohooHTTPServer

HAND_FIELDS = [
    "hand", "started_at", "ended_at", "big_blind", "buy_in", "hero_position",
    "hero_cards", "board", "hero_stack_start", "hero_stack_end", "hero_net",
    "cumulative_net", "hero_result", "final_pot", "action_count", "positions",
]
ACTION_FIELDS = [
    "hand", "seq", "street", "detected_at", "seat", "position", "is_hero",
    "action", "raw_action", "amount", "stack_after", "pot_after", "board",
    "hero_cards",
]


def _row(values):
    return ",".join('"' + str(value).replace('"', '""') + '"' for value in values)


def _action(seq, street, seat, position, is_hero, action, raw, amount=None, stack=None, pot=None):
    return SimpleNamespace(
        seq=seq,
        street=street,
        detected_at="2026-12-17T12:00:00+08:00",
        seat=seat,
        position=position,
        is_hero=is_hero,
        action=action,
        raw_action=raw,
        amount=amount,
        stack_after=stack,
        pot_after=pot,
        board="",
        hero_cards="",
    )


class DBV04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "sohoo.db")

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self):
        db = SohoDB(self.db_path)
        session = db.ensure_session("live_test", "2026-12-17T12:00:00+08:00")
        hand_id = db.create_hand(
            session, 1, "2026-12-17T12:00:00+08:00", 20000, 2400000,
            "As Ks", "BTN", "BL*:BTN:2,400,000",
        )
        actions = [
            _action(1, "preflop", "TL", "UTG", False, "raise", "加注", 60000, 1940000, 60000),
            _action(2, "preflop", "BL", "BTN", True, "raise", "加注", 180000, 2220000, 180000),
            _action(3, "preflop", "TL", "UTG", False, "call", "跟注", 120000, 1820000, 240000),
            _action(4, "flop", "BL", "BTN", True, "bet", "下注", 100000, 2120000, 240000),
        ]
        db.finish_hand(
            hand_id,
            ended_at="2026-12-17T12:01:00+08:00",
            board="2h 7d Jc",
            hero_position="BTN",
            hero_stack_start=2400000,
            hero_stack_end=2680000,
            hero_net=280000,
            cumulative_net=280000,
            hero_result="win",
            final_pot=440000,
            action_count=len(actions),
            positions_summary="",
            actions=actions,
        )
        decision = Decision(
            "raise", "1/2底池", "测试理由",
            prompt_tokens=30, completion_tokens=12, total_tokens=42,
            provider="deepseek", model="deepseek-chat", cost_cny=0.000156,
        )
        db.record_decision(hand_id, decision, street="preflop", position="BTN", opponents=1)
        db.close()
        return hand_id

    def test_overview_and_hero_stats_from_db(self):
        self._seed()
        with SohoDB(self.db_path) as db:
            overview = db.overview()
            self.assertEqual(overview["totals"]["hands"], 1)
            self.assertEqual(overview["totals"]["ai_decisions"], 1)
            self.assertEqual(overview["totals"]["total_tokens"], 42)
            self.assertAlmostEqual(overview["totals"]["cost_cny"], 0.000156)
            self.assertEqual(overview["hero"]["vpip"], 1.0)
            self.assertEqual(overview["hero"]["pfr"], 1.0)
            self.assertEqual(overview["hero"]["three_bet_opportunities"], 1)
            self.assertEqual(overview["hero"]["three_bet_hands"], 1)
            self.assertEqual(len(overview["equity_curve"]), 1)
            hands = db.list_hands()
            item = hands["items"][0]
            self.assertEqual(item["action_ev"], None)
            self.assertEqual(item["game_level"], "10k/20k")
            self.assertEqual(item["ai_decision_count"], 1)
            self.assertEqual(item["last_action"]["seat"], "BL")
            detail = db.get_hand(item["id"])
            self.assertEqual(detail["game_level"], "10k/20k")
            self.assertEqual(len(detail["actions"]), 4)
            self.assertEqual(detail["ai_decisions"][0]["reason"], "测试理由")

    def test_settings_roundtrip_and_runtime_resolution(self):
        with SohoDB(self.db_path) as db:
            db.set_setting("provider", "qwen")
            db.set_setting("api_key_qwen", "sk-secret")
            db.set_setting("model_qwen", "qwen-plus")
            db.set_setting("thinking", "1")
            db.set_setting("timeout", "6")
            db.set_setting("max_tokens", "256")
        config = resolve_ai_config(self.db_path)
        self.assertEqual(config.provider, "qwen")
        self.assertEqual(config.model, "qwen-plus")
        self.assertEqual(config.api_key(), "sk-secret")
        self.assertEqual(config.timeout, 6.0)
        self.assertEqual(config.max_tokens, 256)
        self.assertTrue(config.thinking)
        self.assertEqual(effective_model("deepseek", "deepseek-chat", True), "deepseek-reasoner")
        self.assertEqual(effective_model("qwen", "qwen-plus", True), "qwen-plus")

    def test_game_level_formatting(self):
        self.assertEqual(format_game_level(20000), "10k/20k")
        self.assertEqual(format_game_level(60000), "30k/60k")
        self.assertEqual(format_game_level(120000), "60k/120k")
        self.assertEqual(format_game_level(150000), "75k/150k")
        self.assertEqual(format_game_level(1500000), "750k/1.5m")
        self.assertEqual(format_game_level(None), "")

    def test_existing_database_backfills_game_level(self):
        import sqlite3
        with SohoDB(self.db_path) as db:
            session = db.ensure_session("old", "2026-01-01T00:00:00+08:00")
            db.create_hand(session, 1, "2026-01-01T00:00:00+08:00", 120000, 1000000, "As Ks")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("ALTER TABLE hands DROP COLUMN game_level")
            conn.commit()
        with SohoDB(self.db_path) as db:
            row = db.conn.execute("SELECT game_level FROM hands").fetchone()
            self.assertEqual(row["game_level"], "60k/120k")

    def test_bot_runtime_status_lifecycle_and_stale_detection(self):
        with SohoDB(self.db_path) as db:
            self.assertFalse(db.get_bot_status()["running"])
            db.mark_bot_running(12345, level_bb=20000, goal_hands=10, hands_played=2)
            status = db.get_bot_status()
            self.assertTrue(status["running"])
            self.assertEqual(status["pid"], 12345)
            self.assertEqual(status["level_bb"], 20000)
            self.assertEqual(status["hands_played"], 2)
            self.assertLess(status["heartbeat_age_seconds"], 5)
            db.heartbeat_bot(4)
            self.assertEqual(db.get_bot_status()["hands_played"], 4)
            db.mark_bot_stopped(hands_played=5)
            status = db.get_bot_status()
            self.assertFalse(status["running"])
            self.assertEqual(status["state"], "stopped")
            self.assertEqual(status["hands_played"], 5)
            # A killed process leaves state=running but no heartbeat.
            db.mark_bot_running(222, goal_hands=5)
            old = (datetime.now().astimezone() - timedelta(seconds=60)).isoformat(timespec="seconds")
            db.conn.execute("UPDATE bot_runtime SET heartbeat_at=? WHERE id=1", (old,))
            db.conn.commit()
            status = db.get_bot_status()
            self.assertFalse(status["running"])
            self.assertTrue(status["stale"])
            self.assertGreater(status["heartbeat_age_seconds"], 20)

    def test_card_assets_exist_for_all_52_cards(self):
        cards_dir = os.path.join(os.path.dirname(__file__), "..", "sohoo", "webui", "cards")
        cards = [name for name in os.listdir(cards_dir) if name.endswith(".svg")]
        self.assertEqual(len(cards), 52)
        with open(os.path.join(cards_dir, "Ts.svg"), encoding="utf-8") as fh:
            self.assertIn("10", fh.read())

    def test_legacy_csv_migration_and_delete(self):
        logs = os.path.join(self.tmp.name, "logs")
        os.makedirs(logs)
        hands_path = os.path.join(logs, "history_20261217_120000_hands.csv")
        actions_path = os.path.join(logs, "history_20261217_120000_actions.csv")
        md_path = os.path.join(logs, "history_20261217_120000.md")
        with open(hands_path, "w", encoding="utf-8") as fh:
            fh.write(_row(HAND_FIELDS) + "\n")
            fh.write(_row([1, "2026-12-17T12:00:00+08:00", "2026-12-17T12:01:00+08:00", 20000, 2400000, "BTN", "As Ks", "", 2400000, 2680000, 280000, 280000, "win", 440000, 2, ""]) + "\n")
        with open(actions_path, "w", encoding="utf-8") as fh:
            fh.write(_row(ACTION_FIELDS) + "\n")
            fh.write(_row([1, 1, "preflop", "t", "TL", "UTG", 0, "raise", "加注", 60000, 1940000, 60000, "", "As Ks"]) + "\n")
            fh.write(_row([1, 2, "preflop", "t", "BL", "BTN", 1, "call", "跟注", 60000, 2340000, 120000, "", "As Ks"]) + "\n")
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write("# report")
        with SohoDB(self.db_path) as db:
            summary = db.migrate_legacy(logs)
            self.assertEqual(summary["sessions"], 1)
            self.assertEqual(summary["hands"], 1)
            self.assertEqual(summary["actions"], 2)
            self.assertEqual(db.overview()["totals"]["hands"], 1)
            self.assertEqual(db.list_hands()["items"][0]["game_level"], "10k/20k")
            # idempotent
            again = db.migrate_legacy(logs)
            self.assertEqual(again["skipped_sessions"], 1)
            self.assertEqual(again["hands"], 0)
            deleted = db.delete_legacy_files(logs)
            self.assertEqual(len(deleted), 3)
            self.assertFalse(os.path.exists(hands_path))
            self.assertFalse(os.path.exists(actions_path))
            self.assertFalse(os.path.exists(md_path))


class WebV04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "sohoo.db")
        self.logs = os.path.join(self.tmp.name, "logs")
        os.makedirs(self.logs)
        self.prompt = os.path.join(self.tmp.name, "prompt.md")
        with open(self.prompt, "w", encoding="utf-8") as fh:
            fh.write("initial prompt")
        # Seed one hand and an AI decision.
        db = SohoDB(self.db_path)
        session = db.ensure_session("live_test", "2026-12-17T12:00:00+08:00")
        hand_id = db.create_hand(session, 1, "2026-12-17T12:00:00+08:00", 20000, 2400000, "As Ks", "BTN")
        actions = [
            _action(1, "preflop", "TL", "UTG", False, "raise", "加注", 60000, 1940000, 60000),
            _action(2, "preflop", "BL", "BTN", True, "call", "跟注", 60000, 2340000, 120000),
            _action(3, "flop", "BL", "BTN", True, "bet", "下注", 100000, 2240000, 120000),
        ]
        db.finish_hand(hand_id, ended_at="2026-12-17T12:01:00+08:00", board="2h 7d Jc",
                       hero_position="BTN", hero_stack_start=2400000, hero_stack_end=2680000,
                       hero_net=280000, cumulative_net=280000, hero_result="win", final_pot=440000,
                       action_count=len(actions), positions_summary="", actions=actions)
        db.record_decision(
            hand_id,
            Decision("raise", "1/2底池", "测试理由", prompt_tokens=30,
                     completion_tokens=12, total_tokens=42, provider="deepseek",
                     model="deepseek-chat", cost_cny=0.000156),
            street="preflop", position="BTN", opponents=1,
        )
        db.close()
        with open(os.path.join(self.logs, "sohoo_20261217_120000.log"), "w", encoding="utf-8") as fh:
            fh.write("line one\nline two\n")
        self.server = SohooHTTPServer(
            ("127.0.0.1", 0), SohooHandler,
            db_path=self.db_path, logs_dir=self.logs, prompt_path=self.prompt,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def _json(self, method, path, payload):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_overview_hands_detail_and_logs(self):
        status, overview = self._get("/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(overview["totals"]["hands"], 1)
        self.assertEqual(overview["totals"]["ai_decisions"], 1)
        self.assertEqual(overview["hero"]["vpip"], 1.0)
        status, hands = self._get("/api/hands?page=1&page_size=20")
        self.assertEqual(status, 200)
        self.assertEqual(hands["total"], 1)
        self.assertEqual(hands["items"][0]["action_ev"], None)
        status, detail = self._get(f"/api/hands/{hands['items'][0]['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(len(detail["actions"]), 3)
        self.assertEqual(detail["ai_decisions"][0]["total_tokens"], 42)
        status, logs = self._get("/api/logs/tail?max_bytes=1048576")
        self.assertEqual(status, 200)
        self.assertIn("line two", logs["text"])
        status, bot = self._get("/api/bot/status")
        self.assertEqual(status, 200)
        self.assertFalse(bot["running"])
        self.assertEqual(bot["label"], "已停止")
        with urllib.request.urlopen(self.base + "/cards/As.svg", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"<svg", response.read())

    def test_bot_status_endpoint_reflects_running_bot(self):
        with SohoDB(self.db_path) as db:
            db.mark_bot_running(9876, level_bb=20000, goal_hands=10, hands_played=3)
        status, bot = self._get("/api/bot/status")
        self.assertEqual(status, 200)
        self.assertTrue(bot["running"])
        self.assertEqual(bot["label"], "运行中")
        self.assertEqual(bot["hands_played"], 3)

    def test_prompt_settings_models_and_key_masking(self):
        status, prompt = self._get("/api/prompt")
        self.assertEqual(status, 200)
        self.assertEqual(prompt["text"], "initial prompt")
        status, prompt = self._json("PUT", "/api/prompt", {"text": "new prompt"})
        self.assertEqual(status, 200)
        with open(self.prompt, encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "new prompt")

        status, settings = self._json(
            "PUT", "/api/settings",
            {"provider": "qwen", "api_key": "sk-secret-123456", "model": "qwen-plus", "thinking": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(settings["provider"], "qwen")
        self.assertTrue(settings["has_api_key"]["qwen"])
        self.assertNotIn("sk-secret-123456", json.dumps(settings))
        status, settings = self._get("/api/settings")
        self.assertNotIn("sk-secret-123456", json.dumps(settings))
        self.assertTrue(settings["thinking"])

        with patch(
            "sohoo.web.fetch_models",
            return_value={"models": ["qwen-plus", "qwen3-max"], "source": "api", "warning": ""},
        ) as mocked:
            status, models = self._json("POST", "/api/models", {"provider": "qwen"})
            self.assertEqual(status, 200)
            self.assertEqual(models["models"], ["qwen-plus", "qwen3-max"])
            mocked.assert_called_once()
            self.assertEqual(mocked.call_args[0][0], "qwen")
            self.assertEqual(mocked.call_args[0][1], "sk-secret-123456")


if __name__ == "__main__":
    unittest.main()


class BotRuntimeIntegrationTests(unittest.TestCase):
    def _bot(self, db_path):
        from sohoo.bot import Bot
        from sohoo.history import HandHistory
        from types import SimpleNamespace

        class FakeClicker:
            total = 0
            def entropy(self):
                return 0.0

        class FakeSocial:
            sent_count = 0

        bot = Bot.__new__(Bot)
        bot.level_bb = 20000
        bot.goal_hands = 1
        bot.social_enabled = True
        bot.entropy_enabled = True
        bot.advisor = SimpleNamespace(describe=lambda: "fake-ai")
        bot.history = HandHistory(db_path, "runtime-test")
        bot.max_seconds = 5.0
        bot.hand_count = 0
        bot._last_heartbeat = 0.0
        bot._consecutive_errors = 0
        bot.clicker = FakeClicker()
        bot.social = FakeSocial()
        bot.exiting = False
        bot.done = False
        bot.switch_min_hands = 30
        bot.switch_max_hands = 50
        bot.switch_buyin_multiple = 2.0
        bot.step = lambda: None
        return bot

    def test_run_marks_running_then_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = os.path.join(directory, "test.db")
            bot = self._bot(db_path)
            seen = []

            def step():
                seen.append(bot.history.db.get_bot_status())
                bot.done = True

            bot.step = step
            bot.run()
            self.assertTrue(seen and seen[0]["running"])
            with SohoDB(db_path) as db:
                status = db.get_bot_status()
                self.assertFalse(status["running"])
                self.assertEqual(status["state"], "stopped")

    def test_second_bot_refuses_to_start(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = os.path.join(directory, "test.db")
            with SohoDB(db_path) as db:
                db.mark_bot_running(999999, level_bb=20000, goal_hands=5)
            bot = self._bot(db_path)
            self.assertFalse(bot.run())
            with SohoDB(db_path) as db:
                status = db.get_bot_status()
                self.assertTrue(status["running"])
                self.assertEqual(status["pid"], 999999)
