"""macOS iPhone Mirroring screen capture and click control.

The iPhone Mirroring window is identified through Quartz.  Everything above
this module works in *normalized* coordinates (0..1) relative to the mirrored
window content, because the captured window is a 2x Retina image while mouse
events are posted in logical screen points.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Optional, Tuple

import Quartz

WINDOW_OWNER = "iPhone鏡像輸出"


@dataclass
class WindowInfo:
    window_id: int
    x: float
    y: float
    width: float
    height: float

    @property
    def size(self) -> Tuple[float, float]:
        return self.width, self.height


class Mirror:
    def __init__(self, owner: str = WINDOW_OWNER):
        self.owner = owner
        self._window: Optional[WindowInfo] = None
        self._tmpdir = tempfile.mkdtemp(prefix="sohoo_")
        self._capture_seq = 0

    # ------------------------------------------------------------------ window
    def refresh_window(self) -> WindowInfo:
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID,
        )
        for w in windows:
            if (w.get("kCGWindowOwnerName") or "") != self.owner:
                continue
            # Prefer the largest regular window (the mirrored device content).
            b = w.get("kCGWindowBounds") or {}
            if not b.get("Width") or not b.get("Height"):
                continue
            if w.get("kCGWindowLayer", 0) != 0:
                continue
            self._window = WindowInfo(
                window_id=int(w["kCGWindowNumber"]),
                x=float(b["X"]),
                y=float(b["Y"]),
                width=float(b["Width"]),
                height=float(b["Height"]),
            )
            return self._window
        raise RuntimeError(
            "cannot find the iPhone Mirroring window (iPhone鏡像輸出). "
            "Please open the iPhone Mirroring app first."
        )

    @property
    def window(self) -> WindowInfo:
        return self._window or self.refresh_window()

    # ----------------------------------------------------------------- capture
    def capture(self) -> str:
        """Capture the mirrored window and return a PNG path."""
        self._capture_seq += 1
        path = os.path.join(self._tmpdir, "frame.png")
        w = self.refresh_window()
        ok = False
        for _ in range(3):
            res = subprocess.run(
                ["screencapture", "-x", "-o", "-l", str(w.window_id), path],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 1000:
                ok = True
                break
            time.sleep(0.15)
            w = self.refresh_window()
        if not ok:
            raise RuntimeError("screencapture of the iPhone Mirroring window failed")
        return path

    # ------------------------------------------------------------------- clicks
    def activate(self) -> None:
        subprocess.run(
            ["osascript", "-e", 'tell application "iPhone Mirroring" to activate'],
            capture_output=True,
            text=True,
        )
        time.sleep(0.18)

    def click_norm(self, nx: float, ny: float) -> None:
        """Click at normalized coordinates inside the mirrored window."""
        self.activate()
        w = self.refresh_window()
        nx = min(max(float(nx), 0.001), 0.999)
        ny = min(max(float(ny), 0.001), 0.999)
        point = (w.x + nx * w.width, w.y + ny * w.height)
        for event_type in (
            Quartz.kCGEventMouseMoved,
            Quartz.kCGEventLeftMouseDown,
            Quartz.kCGEventLeftMouseUp,
        ):
            event = Quartz.CGEventCreateMouseEvent(
                None, event_type, point, Quartz.kCGMouseButtonLeft
            )
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            time.sleep(0.045)

    def click_px(self, x: float, y: float, width: int, height: int) -> None:
        """Click at pixel coordinates inside a captured frame."""
        self.click_norm(x / float(width), y / float(height))
