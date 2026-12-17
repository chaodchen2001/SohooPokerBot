from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np
import Quartz

from sohoo.mirror import Mirror


class _FakeData(bytearray):
    """Buffer-protocol object whose bytes() conversion must not be used."""

    def __bytes__(self):
        raise AssertionError("bytes(data) conversion leaks memory")


class MirrorCaptureTests(unittest.TestCase):
    def test_capture_uses_buffer_view_not_bytes_conversion(self):
        pixels = _FakeData(
            bytes(
                [
                    1, 2, 3, 255,
                    4, 5, 6, 255,
                    7, 8, 9, 255,
                    10, 11, 12, 255,
                ]
            )
        )
        mirror = Mirror.__new__(Mirror)
        image = object()
        flags = Quartz.kCGImageAlphaPremultipliedFirst | Quartz.kCGImageByteOrder32Little
        with patch.object(Quartz, "CGWindowListCreateImage", return_value=image), \
             patch.object(Quartz, "CGImageGetWidth", return_value=2), \
             patch.object(Quartz, "CGImageGetHeight", return_value=2), \
             patch.object(Quartz, "CGImageGetBytesPerRow", return_value=8), \
             patch.object(Quartz, "CGImageGetBitsPerPixel", return_value=32), \
             patch.object(Quartz, "CGImageGetBitmapInfo", return_value=flags), \
             patch.object(Quartz, "CGImageGetDataProvider", return_value=object()), \
             patch.object(Quartz, "CGDataProviderCopyData", return_value=pixels):
            frame = mirror._cg_capture(123)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape, (2, 2, 3))
        self.assertEqual(int(frame[0, 0, 0]), 1)
        self.assertEqual(int(frame[1, 1, 2]), 12)


if __name__ == "__main__":
    unittest.main()
