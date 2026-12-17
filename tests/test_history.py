from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from sohoo.cards import Card
from sohoo.history import HandHistory, normalize_action
from sohoo.positions import HERO_SEAT, SeatState, TablePositions


def make_positions(hero_stack=2_000_000.0, stacks=None):
    posmap = {"TL": "UTG", "TR": "HJ", "R": "CO", "BR": "BTN", "BL": "SB", "L": "BB"}
    stacks = stacks or {}
    seats = {}
    for seat, position in posmap.items():
        seats[seat] = SeatState(
            seat=seat,
            occupied=True,
            stack=float(stacks.get(seat, hero_stack)),
            position=position,
            is_hero=(seat == HERO_SEAT),
        )
    return TablePositions(
        seats=seats,
        dealer_seat="BR",
        sb_seat="BL",
        bb_seat="L",
        my_position="SB",
        preflop_order=["TL", "TR", "R", "BR", "BL", "L"],
        postflop_order=["BL", "L", "TL", "TR", "R", "BR"],
        live_players=6,
        live_opponents=5,
    )


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _new_history(self, stem="h"):
        db_path = os.path.join(self.dir, "sohoo.db")
        self.db_path = db_path
        self.stem = stem
        return HandHistory(db_path, stem)

    def _query(self, sql, params=()):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def test_normalize_action(self):
        self.assertEqual(normalize_action("加注"), "raise")
        self.assertEqual(normalize_action("跟注"), "call")
        self.assertEqual(normalize_action("過牌"), "check")
        self.assertEqual(normalize_action("棄牌"), "fold")
        self.assertEqual(normalize_action("ALL IN"), "allin")
        self.assertIsNone(normalize_action("小盲"))

    def test_full_action_order_amounts_and_files(self):
        hh = self._new_history("full")
        positions = make_positions()
        hh.start_hand(
            1,
            [Card("A", "s"), Card("K", "s")],
            [],
            positions,
            buy_in=2_400_000,
            big_blind=20_000,
        )
        # UTG raises; the stack label updates one frame later (pending update).
        hh.observe(1, [], {"TL": "加注"}, {"TL": 2_000_000}, 90_000, positions)
        hh.observe(1, [], {"TL": "加注"}, {"TL": 1_940_000}, 90_000, positions)
        hh.observe(
            1,
            [],
            {"TL": "加注", "TR": "跟注"},
            {"TL": 1_940_000, "TR": 1_940_000},
            150_000,
            positions,
        )
        hh.observe(
            1,
            [],
            {
                "TL": "加注",
                "TR": "跟注",
                "R": "棄牌",
                "BR": "棄牌",
                "BL": "棄牌",
                "L": "跟注",
            },
            {
                "TL": 1_940_000,
                "TR": 1_940_000,
                "R": 2_000_000,
                "BR": 2_000_000,
                "BL": 1_990_000,
                "L": 1_960_000,
            },
            150_000,
            positions,
        )
        board = [Card("2", "h"), Card("7", "d"), Card("J", "c")]
        hh.observe(1, board, {}, {"TL": 1_940_000, "TR": 1_940_000, "L": 1_960_000}, 150_000, positions)
        hh.observe(1, board, {"L": "過牌", "TL": "過牌"}, {"L": 1_960_000, "TL": 1_940_000}, 150_000, positions)
        # Final stack claim (waiting-screen observation) and completion.
        hh.observe(
            1,
            board,
            {"L": "過牌", "TL": "過牌"},
            {
                "TL": 1_940_000,
                "TR": 1_940_000,
                "R": 2_000_000,
                "BR": 2_000_000,
                "BL": 1_990_000,
                "L": 1_960_000,
            },
            150_000,
            positions,
        )
        hh.end_hand(board=board, positions=positions)
        hh.close()

        self.assertEqual([name for name in os.listdir(self.dir) if name.endswith((".csv", ".md"))], [])
        rows = self._query("SELECT * FROM actions ORDER BY seq")
        self.assertEqual(
            [r["action"] for r in rows],
            ["raise", "call", "fold", "fold", "fold", "call", "check", "check"],
        )
        self.assertEqual([r["seat"] for r in rows[:6]], ["TL", "TR", "R", "BR", "BL", "L"])
        self.assertEqual(rows[0]["amount"], 60000.0)
        self.assertEqual(rows[1]["amount"], 60000.0)
        self.assertEqual(rows[5]["amount"], 40000.0)
        self.assertEqual(rows[6]["street"], "flop")
        self.assertEqual(rows[6]["board"], "2h 7d Jc")
        self.assertEqual(rows[4]["is_hero"], 1)
        hands = self._query("SELECT * FROM hands")
        self.assertEqual(len(hands), 1)
        self.assertEqual(hands[0]["session_hand"], 1)
        self.assertEqual(hands[0]["hero_position"], "SB")
        self.assertEqual(hands[0]["game_level"], "10k/20k")
        self.assertEqual(hands[0]["buy_in"], 2400000.0)
        self.assertEqual(hands[0]["action_count"], 8)

    def test_same_label_stack_change_is_not_a_new_action(self):
        # The seat label can stay identical for a delayed stack update.  We
        # choose to absorb the change into the previous action instead of
        # emitting a possibly false second call/raise.
        hh = self._new_history("no_repeat")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {"TL": "加注"}, {"TL": 1_940_000}, 90_000, positions)
        hh.observe(1, [], {"TL": "加注", "TR": "跟注"}, {"TL": 1_940_000, "TR": 1_940_000}, 150_000, positions)
        hh.observe(1, [], {"TL": "加注", "TR": "跟注"}, {"TL": 1_880_000, "TR": 1_940_000}, 210_000, positions)
        actions = hh._current.actions
        self.assertEqual([a.action for a in actions], ["raise", "call"])
        self.assertEqual(actions[0].amount, 120_000)
        hh.close()

    def test_stack_update_without_other_action_does_not_create_duplicate(self):
        hh = self._new_history("pending")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {"TL": "加注"}, {"TL": 2_000_000}, 90_000, positions)
        self.assertEqual(len(hh._current.actions), 1)
        self.assertIsNone(hh._current.actions[0].amount)
        hh.observe(1, [], {"TL": "加注"}, {"TL": 1_940_000}, 90_000, positions)
        self.assertEqual(len(hh._current.actions), 1)
        self.assertEqual(hh._current.actions[0].amount, 60_000)
        hh.close()

    def test_hero_bankroll_from_waiting_observation(self):
        hh = self._new_history("bankroll")
        positions = make_positions(hero_stack=2_000_000)
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, buy_in=2_400_000, big_blind=20_000)
        hh.observe(1, [], {}, {"BL": 2_000_000}, 0, positions)
        hh.observe(1, [], {}, {"BL": 2_300_000}, 0, positions)
        hh.end_hand(board=[], positions=positions)
        hh.close()
        row = self._query("SELECT * FROM hands")[0]
        self.assertEqual(row["hero_stack_start"], 2000000.0)
        self.assertEqual(row["hero_stack_end"], 2300000.0)
        self.assertEqual(row["hero_net"], 300000.0)
        self.assertEqual(row["hero_result"], "win")
        self.assertEqual(row["cumulative_net"], 300000.0)

    def test_decision_is_recorded_on_the_current_hand(self):
        from sohoo.decision import Decision

        hh = self._new_history("decision")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        decision = Decision(
            "raise", "1/2底池", "价值下注", prompt_tokens=11,
            completion_tokens=7, total_tokens=18, provider="deepseek",
            model="deepseek-chat", cost_cny=0.0001,
        )
        hh.record_decision(decision, street="preflop", position="SB", opponents=5)
        hh.end_hand(board=[], positions=positions)
        hh.close()
        row = self._query("SELECT * FROM ai_decisions")[0]
        self.assertEqual(row["action"], "raise")
        self.assertEqual(row["preset"], "1/2底池")
        self.assertEqual(row["reason"], "价值下注")
        self.assertEqual(row["total_tokens"], 18)
        self.assertEqual(row["provider"], "deepseek")
        self.assertEqual(row["model"], "deepseek-chat")
        self.assertIsNone(row["action_ev"])

    def test_current_action_path_is_full_hand_and_resets_on_new_hand(self):
        hh = self._new_history("path")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {"TL": "加注"}, {"TL": 1_940_000}, 90_000, positions)
        hh.observe(
            1,
            [],
            {"TL": "加注", "TR": "跟注"},
            {"TL": 1_940_000, "TR": 1_940_000},
            150_000,
            positions,
        )
        board = [Card("2", "h"), Card("7", "d"), Card("J", "c")]
        hh.observe(1, board, {}, {"TL": 1_940_000, "TR": 1_940_000}, 150_000, positions)
        hh.observe(
            1,
            board,
            {"TL": "過牌", "TR": "下注"},
            {"TL": 1_940_000, "TR": 1_800_000},
            150_000,
            positions,
        )
        path = hh.current_action_path()
        self.assertEqual(
            [a["action"] for a in path],
            ["raise", "call", "check", "bet"],
        )
        self.assertEqual([a["street"] for a in path], ["preflop", "preflop", "flop", "flop"])
        self.assertEqual(path[0]["seq"], 1)
        self.assertEqual(path[0]["seat"], "TL")
        self.assertEqual(path[0]["position"], "UTG")
        self.assertEqual(path[0]["amount"], 60_000)
        self.assertEqual(path[0]["stack_after"], 1_940_000)
        self.assertEqual(path[-1]["raw_action"], "下注")
        self.assertFalse(path[0]["is_hero"])

        hh.start_hand(2, [Card("Q", "s"), Card("Q", "d")], [], positions, big_blind=20_000)
        self.assertEqual(hh.current_action_path(), [])
        hh.close()

    def test_current_seat_state_tracks_folds_labels_and_stacks(self):
        hh = self._new_history("state")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(
            1,
            [],
            {"BR": "棄牌", "TL": "棄牌"},
            {"BR": 1_900_000, "TL": 1_800_000, "BL": 1_700_000},
            0,
            positions,
        )
        state = hh.current_seat_state()
        self.assertTrue(state["BR"]["folded"])
        self.assertEqual(state["BR"]["last_action"], "棄牌")
        self.assertEqual(state["TL"]["last_action"], "棄牌")
        self.assertEqual(state["BL"]["stack"], 1_700_000)
        hh.close()

    def test_history_keeps_latest_stack_when_lightweight_ocr_misses(self):
        hh = self._new_history("stack")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {}, {"BL": 1_500_000}, 0, positions)
        hh.observe(1, [], {}, {}, 0, positions)
        self.assertEqual(hh._obs["BL"].stack, 1_500_000)
        hh.close()

    def test_parse_buyin_range(self):
        from sohoo.ocr import TextItem
        from sohoo.screen import parse_buyin_range

        items = [
            TextItem("盲注", 0.99, 400, 100, 500, 130),
            TextItem("500K/1M", 0.99, 420, 150, 550, 190),
            TextItem("最小/最大 買入", 0.99, 760, 100, 980, 130),
            TextItem("30M/120M", 0.99, 760, 150, 900, 190),
            TextItem("6.27M/15.67M", 0.99, 600, 190, 800, 230),
        ]
        self.assertEqual(parse_buyin_range(items, 1324, 688), (30_000_000.0, 120_000_000.0, "30M/120M"))
        # A transient game/waiting screen can contain "盲注 10K/20K"; that is
        # not a buy-in range and must not overwrite the table's buy-in.
        transient = [
            TextItem("盲注", 0.40, 400, 100, 500, 130),
            TextItem("10K/20K", 0.40, 420, 150, 550, 190),
        ]
        self.assertIsNone(parse_buyin_range(transient, 1324, 688))

    def test_allin_player_is_not_recorded_again_on_later_street(self):
        hh = self._new_history("allin")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {"BR": "ALLIN"}, {"BR": 0}, 100_000, positions)
        board = [Card("2", "h"), Card("7", "d"), Card("J", "c")]
        hh.observe(1, board, {}, {"BR": 0}, 100_000, positions)
        hh.observe(1, board, {"BR": "ALLIN"}, {"BR": 0}, 100_000, positions)
        self.assertEqual(
            [a.action for a in hh._current.actions if a.seat == "BR"], ["allin"]
        )
        hh.close()

    def test_final_pot_is_not_overwritten_with_none(self):
        hh = self._new_history("pot")
        positions = make_positions()
        hh.start_hand(1, [Card("A", "s"), Card("K", "s")], [], positions, big_blind=20_000)
        hh.observe(1, [], {}, {}, 4_400_000, positions)
        hh.observe(1, [], {}, {}, None, positions)
        self.assertEqual(hh._current.final_pot, 4_400_000)
        hh.close()


class SwitchConditionTests(unittest.TestCase):
    def _bot(self, hero_stack, buyin, hand_count, interval, last_switch, goal=100):
        from sohoo.bot import Bot

        class FakeHistory:
            def last_hero_stack(self):
                return hero_stack

        bot = Bot.__new__(Bot)
        bot.exiting = False
        bot.ui_goal = None
        bot.hand_count = hand_count
        bot.goal_hands = goal
        bot.last_switch_hand = last_switch
        bot.switch_interval = interval
        bot.buyin_amount = buyin
        bot.switch_buyin_multiple = 2.0
        bot.history = FakeHistory()
        return bot

    def test_requires_interval_and_low_stack(self):
        bot = self._bot(4_000_000, 2_400_000, 40, 30, 0)
        self.assertTrue(bot._should_switch_tables())
        bot.switch_interval = 41
        self.assertFalse(bot._should_switch_tables())
        bot.switch_interval = 30
        bot.buyin_amount = 2_400_000
        bot.history.last_hero_stack = lambda: 5_000_000
        self.assertFalse(bot._should_switch_tables())

    def test_does_not_switch_at_goal_or_without_buyin(self):
        bot = self._bot(4_000_000, 2_400_000, 100, 30, 0, goal=100)
        self.assertFalse(bot._should_switch_tables())
        bot = self._bot(4_000_000, None, 40, 30, 0)
        self.assertFalse(bot._should_switch_tables())


if __name__ == "__main__":
    unittest.main()
