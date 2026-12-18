from __future__ import annotations

import json
import os
import tempfile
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
from sohoo.decision import PRESETS


class _Card:
    def __init__(self, acpc: str):
        self._acpc = acpc

    def acpc(self) -> str:
        return self._acpc

    def __str__(self) -> str:
        return self._acpc


class AIAdvisorTests(unittest.TestCase):
    api_key_env = "SOHOO_TEST_API_KEY"

    def setUp(self):
        self.old_key = os.environ.get(self.api_key_env)
        os.environ[self.api_key_env] = "test-key"
        self.request_count = 0
        self.last_request = None
        self.response_content = json.dumps(
            {"action": "raise", "preset": "1/2底池", "reason": "测试解释"}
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
                        "usage": {
                            "prompt_tokens": 30,
                            "completion_tokens": 12,
                            "total_tokens": 42,
                        },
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
            max_tokens=128,
            cache_seconds=30.0,
        )
        self.engine = AIDecisionAdvisor(self.config)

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
        self.assertEqual(decision.reason, "测试解释")
        self.assertEqual(self.request_count, 1)
        self.assertEqual(self.last_request["path"], "/chat/completions")
        self.assertEqual(self.last_request["authorization"], "Bearer test-key")
        self.assertEqual(self.last_request["body"]["model"], "test-model")
        self.assertEqual(self.last_request["body"]["max_tokens"], 128)
        messages = self.last_request["body"]["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("GTO", messages[0]["content"])
        self.assertIn('"action"', messages[0]["content"])
        self.assertNotIn('"equity"', messages[0]["content"])
        self.assertEqual(messages[1]["role"], "user")
        self.assertIn('"hero"', messages[1]["content"])
        self.assertIn('"players"', messages[1]["content"])

        # The automation layer may mutate a Decision (option clamping).  A
        # cached object must not leak that mutation into the next retry.
        decision.action = "fold"
        again = self._call()
        self.assertEqual(again.action, "raise")
        self.assertEqual(self.request_count, 1)

    def test_usage_tokens_are_preserved_and_cache_hits_are_zero(self):
        decision = self._call()
        self.assertEqual(decision.prompt_tokens, 30)
        self.assertEqual(decision.completion_tokens, 12)
        self.assertEqual(decision.total_tokens, 42)
        self.assertEqual(decision.provider, "deepseek")
        self.assertEqual(decision.model, "test-model")
        self.assertFalse(decision.cached)
        self.assertIsNone(decision.cost_cny)
        again = self._call()
        self.assertTrue(again.cached)
        self.assertEqual(again.total_tokens, 0)
        self.assertEqual(again.cost_cny, 0.0)

    def test_cost_is_estimated_for_known_model(self):
        self.engine.config.model = "deepseek-chat"
        decision = self._call()
        self.assertAlmostEqual(decision.cost_cny, (30 * 2.0 + 12 * 8.0) / 1_000_000)

    def test_thinking_depth_maps_to_provider_specific_settings(self):
        self.engine.config.cache_seconds = 0.0
        self.engine.config.provider = "deepseek"
        self.engine.config.model = "deepseek-chat"
        self.engine.config.thinking = True
        self._call()
        self.assertEqual(self.last_request["body"]["model"], "deepseek-reasoner")
        self.assertNotIn("enable_thinking", self.last_request["body"])

        self.engine.config.provider = "qwen"
        self.engine.config.model = "qwen-plus"
        self._call()
        self.assertEqual(self.last_request["body"]["model"], "qwen-plus")
        self.assertTrue(self.last_request["body"]["enable_thinking"])

        self.engine.config.thinking = False
        self._call()
        self.assertFalse(self.last_request["body"]["enable_thinking"])

    def test_state_includes_hero_suited_and_pair_flags(self):
        def state_for(cards):
            return self.engine._build_state(
                hero=[_Card(card) for card in cards],
                board=[],
                opponents=1,
                call_amount=0.0,
                pot=None,
                can_raise=True,
                raise_is_allin=False,
                after_ratio=0.0,
                position="BTN",
                effective_stack=None,
                my_stack=None,
                live_players=None,
                table={},
            )

        suited = state_for(["As", "Ks"])["hero"]
        self.assertTrue(suited["suited"])
        self.assertFalse(suited["pair"])
        offsuit = state_for(["As", "Kh"])["hero"]
        self.assertFalse(offsuit["suited"])
        self.assertFalse(offsuit["pair"])
        pair = state_for(["Td", "Tc"])["hero"]
        self.assertFalse(pair["suited"])
        self.assertTrue(pair["pair"])

    def test_prompt_is_snapshotted_at_engine_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            prompt_path = os.path.join(directory, "prompt.md")
            with open(prompt_path, "w", encoding="utf-8") as fh:
                fh.write("PROMPT-AT-START")
            config = AIConfig(
                api_key_env=self.api_key_env,
                base_url=self.base_url,
                model="test-model",
                prompt_path=prompt_path,
                timeout=2.0,
                temperature=0.0,
                max_tokens=128,
                cache_seconds=0.0,
            )
            old_engine = self.engine
            try:
                self.engine = AIDecisionAdvisor(config)
                with open(prompt_path, "w", encoding="utf-8") as fh:
                    fh.write("PROMPT-CHANGED-WHILE-RUNNING")
                self._call()
                self.assertEqual(
                    self.last_request["body"]["messages"][0]["content"],
                    "PROMPT-AT-START",
                )
            finally:
                self.engine = old_engine

    def test_json_code_fence_is_accepted(self):
        self.response_content = "```json\n" + self.response_content + "\n```"
        decision = self._call()
        self.assertEqual(decision.action, "raise")
        self.assertEqual(decision.preset, "1/2底池")

    def test_extra_fields_are_ignored_but_reason_is_kept(self):
        self.response_content = json.dumps(
            {
                "action": "raise",
                "preset": "全底池",
                "reason": "a concise explanation",
                "equity": 0.9,
            }
        )
        decision = self._call()
        self.assertEqual(decision.action, "raise")
        self.assertEqual(decision.preset, "全底池")
        self.assertEqual(decision.reason, "a concise explanation")

    def test_missing_or_non_string_reason_is_empty(self):
        self.engine.config.cache_seconds = 0.0
        self.response_content = json.dumps({"action": "fold"})
        self.assertEqual(self._call().reason, "")
        self.response_content = json.dumps({"action": "fold", "reason": ["bad"]})
        self.assertEqual(self._call().reason, "")

    def test_long_reason_is_truncated(self):
        self.engine.config.cache_seconds = 0.0
        self.response_content = json.dumps(
            {"action": "fold", "reason": "很长的解释" * 30}
        )
        decision = self._call()
        self.assertEqual(len(decision.reason), 60)
        self.assertTrue(decision.reason.endswith("…"))

    def test_invalid_response_raises(self):
        self.response_content = "not a json object"
        with self.assertRaises(AIDecisionError):
            self._call()

    def test_http_error_raises(self):
        self.http_status = 500
        with self.assertRaises(AIDecisionError):
            self._call()

    def test_raise_is_rejected_when_can_raise_false(self):
        with self.assertRaises(AIDecisionError):
            self._call(can_raise=False)

    def test_minimal_fold_and_check_call(self):
        self.engine.config.cache_seconds = 0.0
        self.response_content = json.dumps({"action": "fold"})
        self.assertEqual(self._call().action, "fold")
        self.response_content = json.dumps({"action": "check_call"})
        decision = self._call()
        self.assertEqual(decision.action, "check_call")
        self.assertIsNone(decision.preset)

    def test_missing_key_raises(self):
        config = AIConfig(api_key_env="SOHOO_DOES_NOT_EXIST_ENV")
        with self.assertRaises(AIDecisionError):
            AIDecisionAdvisor(config)

    def test_default_api_key_env_and_model_and_max_tokens(self):
        self.assertEqual(DEFAULT_API_KEY_ENV, "MY_DS_APIKEY")
        self.assertEqual(DEFAULT_MODEL, "deepseek-chat")
        self.assertEqual(AIConfig().max_tokens, 128)


if __name__ == "__main__":
    unittest.main()
