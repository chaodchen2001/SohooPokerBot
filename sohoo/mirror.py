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

import cv2
import numpy as np
import Quartz
from AppKit import (
    NSApplicationActivateAllWindows,
    NSApplicationActivateIgnoringOtherApps,
    NSRunningApplication,
    NSWorkspace,
)

WINDOW_OWNER = "iPhone鏡像輸出"
MIRROR_BUNDLE_ID = "com.apple.ScreenContinuity"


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
    def _cg_capture(self, window_id: int):
        """Capture one window in-process; avoid spawning screencapture per frame."""
        try:
            image = Quartz.CGWindowListCreateImage(
                Quartz.CGRectNull,
                Quartz.kCGWindowListOptionIncludingWindow,
                window_id,
                Quartz.kCGWindowImageBoundsIgnoreFraming,
            )
            if image is None:
                return None
            width = int(Quartz.CGImageGetWidth(image))
            height = int(Quartz.CGImageGetHeight(image))
            bpr = int(Quartz.CGImageGetBytesPerRow(image))
            bpp = int(Quartz.CGImageGetBitsPerPixel(image))
            info = int(Quartz.CGImageGetBitmapInfo(image))
            if width <= 0 or height <= 0 or bpp != 32:
                return None
            # This display exposes kCGImageAlphaPremultipliedFirst |
            # kCGImageByteOrder32Little, i.e. BGRA bytes in memory.  Fall back
            # to the system screencapture path for any unexpected layout.
            if not (info & Quartz.kCGImageAlphaPremultipliedFirst) or not (
                info & Quartz.kCGImageByteOrder32Little
            ):
                return None
            provider = Quartz.CGImageGetDataProvider(image)
            data = Quartz.CGDataProviderCopyData(provider)
            # Do NOT use bytes(data) here.  PyObjC's bytes() conversion of this
            # __NSCFData leaks roughly 4 MB per frame (36GB after a long run).
            # A buffer view reads the CFData in place; the returned frame below
            # is a contiguous copy, so it stays valid after data is released by
            # PyObjC.  The CGImage/CFData wrappers are managed by PyObjC; do not
            # call CGImageRelease/CFRelease on them from Python (double free).
            raw = np.frombuffer(memoryview(data), dtype=np.uint8)
            rows = raw.reshape(height, bpr)
            bgra = rows[:, : width * 4].reshape(height, width, 4)
            return np.ascontiguousarray(bgra[:, :, :3])
        except Exception:
            return None

    def _screencapture_frame(self):
        """Fallback capture path used only if Quartz capture fails."""
        path = os.path.join(self._tmpdir, "frame.png")
        w = self.window
        for _ in range(3):
            res = subprocess.run(
                ["screencapture", "-x", "-o", "-l", str(w.window_id), path],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 1000:
                frame = cv2.imread(path)
                if frame is not None:
                    return frame
            time.sleep(0.15)
            try:
                w = self.refresh_window()
            except Exception:
                pass
        raise RuntimeError("screencapture of the iPhone Mirroring window failed")

    def grab(self):
        """Capture the mirrored window as an in-memory BGR frame."""
        w = self.window
        frame = self._cg_capture(w.window_id)
        if frame is None:
            try:
                w = self.refresh_window()
            except Exception:
                pass
            frame = self._cg_capture(w.window_id)
        if frame is None:
            frame = self._screencapture_frame()
        return frame

    def capture(self) -> str:
        """Backward-compatible helper: grab once and save a JPEG path."""
        self._capture_seq += 1
        frame = self.grab()
        path = os.path.join(self._tmpdir, "frame.jpg")
        ok = cv2.imwrite(path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            raise RuntimeError("failed to save captured frame")
        return path

    # ------------------------------------------------------------------- clicks
    def activate(self) -> None:
        try:
            front = NSWorkspace.sharedWorkspace().frontmostApplication()
            if front is not None and front.bundleIdentifier() == MIRROR_BUNDLE_ID:
                return
            apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(
                MIRROR_BUNDLE_ID
            )
            if apps:
                apps[0].activateWithOptions_(
                    NSApplicationActivateIgnoringOtherApps
                    | NSApplicationActivateAllWindows
                )
                time.sleep(0.12)
                return
        except Exception:
            pass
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
