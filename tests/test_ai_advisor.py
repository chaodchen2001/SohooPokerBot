from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sohoo.ai_advisor import (
    AIConfig,
    AIDecisionAdvisor,
    AIDecisionError,
    DEFAULT_API_KEY_ENV,
    DEFAULT_MODEL,
)
from sohoo.decision import Decision, PRESETS


class _Card:
    def __init__(self, acpc: str):
        self._acpc = acpc

    def acpc(self) -> str:
        return self._acpc

    def __str__(self) -> str:
        return self._acpc


class _Fallback:
    def __init__(self):
        self.calls = 0

    def describe(self) -> str:
        return "test-fallback"

    def decide(self, hero, board, opponents, call_amount, **kwargs):
        self.calls += 1
        return Decision(
            "fold",
            None,
            0.0,
            1.0 / (opponents + 1),
            None,
            "fallback decision",
            opponents,
        )


class AIAdvisorTests(unittest.TestCase):
    api_key_env = "SOHOO_TEST_API_KEY"

    def setUp(self):
        self.old_key = os.environ.get(self.api_key_env)
        os.environ[self.api_key_env] = "test-key"
        self.fallback = _Fallback()
        self.request_count = 0
        self.last_request = None
        self.response_content = json.dumps(
            {
                "action": "raise",
                "preset": "1/2底池",
                "equity": 0.65,
                "share": 0.25,
                "pot_odds": 0.3,
                "reason": "GTO value raise",
                "opponents": 3,
            }
        )
        self.http_status = 200

        test_case = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                test_case.request_count += 1
                test_case.last_request = {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": json.loads(raw.decode("utf-8")),
                }
                if test_case.http_status >= 400:
                    self.send_response(test_case.http_status)
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"fake failure"}}')
                    return
                content = test_case.response_content
                body = json.dumps(
                    {
                        "choices": [{"message": {"content": content}}],
                        "usage": {"total_tokens": 42},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.config = AIConfig(
            api_key_env=self.api_key_env,
            base_url=self.base_url,
            model="test-model",
            timeout=2.0,
            temperature=0.0,
            max_tokens=200,
            cache_seconds=30.0,
        )
        self.engine = AIDecisionAdvisor(self.config, fallback=self.fallback)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self.old_key is None:
            os.environ.pop(self.api_key_env, None)
        else:
            os.environ[self.api_key_env] = self.old_key

    def _call(self, can_raise=True):
        table = {
            "hand_number": 7,
            "big_blind": 20000,
            "players": [
                {"seat": "BL", "position": "BTN", "stack": 2000000.0, "folded": False, "is_hero": True, "last_action": None},
                {"seat": "BR", "position": "SB", "stack": 1800000.0, "folded": False, "is_hero": False, "last_action": "跟注"},
            ],
            "available_actions": ["fold", "call", "raise"],
            "allowed_presets": list(PRESETS),
            "call_kind": "call",
            "call_is_allin": False,
            "dealer_seat": "BL",
        }
        return self.engine.decide(
            [_Card("As"), _Card("Ks")],
            [],
            3,
            20000.0,
            pot=50000.0,
            can_raise=can_raise,
            raise_is_allin=False,
            after_ratio=0.6,
            position="BTN",
            effective_stack=1800000.0,
            my_stack=2000000.0,
            live_players=4,
            table=table,
        )

    def test_api_round_trip_and_cache(self):
        decision = self._call()
        self.assertEqual(decision.action, "raise")
        self.assertEqual(decision.preset, "1/2底池")
        self.assertAlmostEqual(decision.equity, 0.65)
        self.assertAlmostEqual(decision.share, 1.0 / 4.0)
        self.assertAlmostEqual(decision.pot_odds, 20000.0 / 70000.0)
        self.assertEqual(decision.reason, "GTO value raise")
        self.assertEqual(decision.opponents, 3)
        self.assertEqual(self.request_count, 1)
        self.assertEqual(self.last_request["path"], "/chat/completions")
        self.assertEqual(self.last_request["authorization"], "Bearer test-key")
        self.assertEqual(self.last_request["body"]["model"], "test-model")
        messages = self.last_request["body"]["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("GTO", messages[0]["content"])
        self.assertEqual(messages[1]["role"], "user")
        self.assertIn('"hero"', messages[1]["content"])
        self.assertIn('"players"', messages[1]["content"])
        self.assertEqual(self.fallback.calls, 0)

        # The automation layer may mutate a Decision (option clamping).  A
        # cached object must not leak that mutation into the next retry.
        decision.action = "fold"
        again = self._call()
        self.assertEqual(again.action, "raise")
        self.assertEqual(self.request_count, 1)

    def test_json_code_fence_is_accepted(self):
        self.response_content = "```json\n" + self.response_content + "\n```"
        decision = self._call()
        self.assertEqual(decision.action, "raise")
        self.assertEqual(decision.preset, "1/2底池")

    def test_invalid_response_uses_fallback(self):
        self.response_content = "not a json object"
        decision = self._call()
        self.assertEqual(decision.action, "fold")
        self.assertEqual(self.fallback.calls, 1)

    def test_http_error_uses_fallback(self):
        self.http_status = 500
        decision = self._call()
        self.assertEqual(decision.action, "fold")
        self.assertEqual(self.fallback.calls, 1)

    def test_raise_is_rejected_when_can_raise_false(self):
        decision = self._call(can_raise=False)
        self.assertEqual(decision.action, "fold")
        self.assertEqual(self.fallback.calls, 1)

    def test_missing_key_raises(self):
        config = AIConfig(api_key_env="SOHOO_DOES_NOT_EXIST_ENV")
        with self.assertRaises(AIDecisionError):
            AIDecisionAdvisor(config)

    def test_default_api_key_env_is_user_specified(self):
        self.assertEqual(DEFAULT_API_KEY_ENV, "MY_DS_APIKEY")
        self.assertEqual(DEFAULT_MODEL, "deepseek-chat")


if __name__ == "__main__":
    unittest.main()
