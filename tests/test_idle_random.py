from __future__ import annotations

import random
import unittest

from sohoo.bot import Bot, SAFE_IDLE_RECTS
from sohoo.social import SpatialClicker


class IdleRandomTests(unittest.TestCase):
    def test_idle_delay_is_variable_and_not_a_fixed_short_cadence(self):
        bot = Bot.__new__(Bot)
        bot.rng = random.Random(123)
        values = [bot._idle_delay() for _ in range(400)]
        self.assertGreaterEqual(min(values), 12.0)
        self.assertLessEqual(max(values), 120.0)
        self.assertGreater(len(set(values)), 100)
        self.assertTrue(any(v < 24.0 for v in values))
        self.assertTrue(any(v > 60.0 for v in values))

    def test_idle_points_stay_inside_safe_rects_and_are_not_a_fixed_sequence(self):
        clicker = SpatialClicker(seed=7)
        points = [clicker.pick_idle_point(SAFE_IDLE_RECTS) for _ in range(200)]
        self.assertTrue(all(point is not None for point in points))
        for nx, ny in points:
            self.assertTrue(
                any(
                    rect.x0 <= nx <= rect.x1 and rect.y0 <= ny <= rect.y1
                    for rect in SAFE_IDLE_RECTS
                ),
                (nx, ny),
            )
        self.assertGreater(len({(round(nx, 4), round(ny, 4)) for nx, ny in points}), 50)


if __name__ == "__main__":
    unittest.main()
