from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np

from sohoo.ocr import OCR


class _FakeRequest:
    def __init__(self):
        self.results_called = 0

    def results(self):
        self.results_called += 1
        return []


class _FakeHandler:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    def performRequests_error_(self, requests, error):
        self.calls += 1
        if self.failures[0] > 0:
            self.failures[0] -= 1
            raise RuntimeError("fake Vision failure")


class OCRRetryTests(unittest.TestCase):
    def test_fresh_request_and_retry_on_vision_failure(self):
        ocr = OCR()
        requests = []
        handlers = []
        failures = [1]

        def make_request():
            r = _FakeRequest()
            requests.append(r)
            return r

        def make_handler():
            h = _FakeHandler(failures)
            handlers.append(h)
            return h

        ocr._new_request = make_request
        with patch("sohoo.ocr.time.sleep"):
            items = ocr._perform(make_handler, 10, 10)
        self.assertEqual(items, [])
        self.assertEqual(len(requests), 2)
        self.assertEqual(len(handlers), 2)
        self.assertEqual(requests[0].results_called, 0)
        self.assertEqual(requests[1].results_called, 1)

    def test_high_res_pass_failure_falls_back_to_normal_items(self):
        from sohoo.bot import Bot
        from sohoo.ocr import TextItem

        class FatalVisionError(BaseException):
            pass

        class FailOCR:
            def recognize_frame(self, *args, **kwargs):
                raise FatalVisionError("optional high-res pass failed")

        bot = Bot.__new__(Bot)
        bot.ocr = FailOCR()
        bot._pos_items_frame = None
        bot._pos_items_cache = None
        bot._pos_items_high_res = None
        item = TextItem("跟注", 0.99, 1, 2, 3, 4)
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        with patch("sohoo.bot.LOG.exception"):
            self.assertEqual(
                bot._position_items(frame, [item], 10, 10, high_res=True), [item]
            )
        self.assertEqual(
            bot._position_items(frame, [item], 10, 10, high_res=False), [item]
        )

    def test_keyboard_interrupt_is_not_swallowed(self):
        ocr = OCR()

        def make_request():
            return _FakeRequest()

        def make_handler():
            class InterruptingHandler:
                def performRequests_error_(self, requests, error):
                    raise KeyboardInterrupt()

            return InterruptingHandler()

        ocr._new_request = make_request
        with self.assertRaises(KeyboardInterrupt):
            ocr._perform(make_handler, 10, 10)


if __name__ == "__main__":
    unittest.main()
