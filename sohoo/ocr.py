"""Apple Vision text recognition wrapper with normalized (pixel) boxes."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import time
from typing import Iterable, List, Optional, Sequence

import cv2
import objc
import Vision
from Foundation import NSData, NSURL

LOG = logging.getLogger("sohoo.ocr")


@dataclass
class TextItem:
    text: str
    confidence: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2.0

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


class OCR:
    def __init__(self, languages: Sequence[str] = ("zh-Hant", "en-US")):
        self.languages = list(languages)

    def _new_request(self):
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(list(self.languages))
        request.setUsesLanguageCorrection_(False)
        return request

    @staticmethod
    def _items_from_results(results, width: int, height: int) -> List[TextItem]:
        items: List[TextItem] = []
        for obs in results:
            candidates = obs.topCandidates_(1)
            if not candidates:
                continue
            cand = candidates[0]
            bb = obs.boundingBox()
            x0 = bb.origin.x * width
            y0 = (1.0 - bb.origin.y - bb.size.height) * height
            x1 = (bb.origin.x + bb.size.width) * width
            y1 = (1.0 - bb.origin.y) * height
            items.append(
                TextItem(
                    text=str(cand.string()),
                    confidence=float(cand.confidence()),
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                )
            )
        return items

    def _perform(self, make_handler, width: int, height: int) -> List[TextItem]:
        """Run Vision with a fresh request and handler, inside an autorelease pool.

        A long-lived VNRecognizeTextRequest retains results and Vision state
        between calls.  Reusing one request for an entire session eventually
        caused the high-resolution position pass to fail inside
        ``performRequests``.  Building a fresh request/handler for each
        recognition (and draining PyObjC's autoreleased objects per call) keeps
        memory bounded and makes one failed attempt safely retryable.
        """
        last_error: Optional[BaseException] = None
        for attempt in range(2):
            try:
                with objc.autorelease_pool():
                    handler = make_handler()
                    request = self._new_request()
                    handler.performRequests_error_([request], None)
                    results = request.results() or []
                    return self._items_from_results(results, width, height)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                last_error = exc
                LOG.warning("Vision OCR attempt %d failed: %s", attempt + 1, exc)
                if attempt == 0:
                    time.sleep(0.05)
        if last_error is not None:
            if isinstance(last_error, Exception):
                raise last_error
            # Keep a non-Exception Vision object exception from escaping the
            # optional high-resolution pass; the normal automation loop can
            # treat it as a retryable OCR failure.
            raise RuntimeError("Vision OCR failed") from last_error
        raise RuntimeError("Vision OCR failed without an exception")

    def recognize(self, path: str, width: int, height: int) -> List[TextItem]:
        def make_handler():
            return Vision.VNImageRequestHandler.alloc().initWithURL_options_(
                NSURL.fileURLWithPath_(path), {}
            )

        return self._perform(make_handler, width, height)

    def recognize_frame(
        self,
        frame,
        width: int,
        height: int,
        jpeg_quality: int = 90,
    ) -> List[TextItem]:
        """OCR an in-memory BGR frame without writing a temporary image.

        A JPEG data buffer avoids the per-frame PNG file write/read and the
        short-lived ``screencapture`` subprocess.  The card recognizer still
        works on the lossless raw frame.
        """
        ok, encoded = cv2.imencode(
            ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)]
        )
        if not ok:
            raise RuntimeError("failed to encode frame for OCR")
        encoded_bytes = encoded.tobytes()

        def make_handler():
            data = NSData.dataWithBytes_length_(encoded_bytes, len(encoded_bytes))
            return Vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})

        return self._perform(make_handler, width, height)


# --------------------------------------------------------------------- helpers
def compact(text: str) -> str:
    """Strip whitespace and common punctuation, and normalize a few OCR variants."""
    out = []
    for ch in text:
        if ch.isspace():
            continue
        out.append(ch)
    s = "".join(out)
    pairs = (
        "游遊 戏戲 弃棄 过過 开開 选選 择擇 吗嗎 头頭 ?？ "
        "确確 认認 关關 击擊 时時 间間 动動 态態 满滿 员員 级級 别別 场場 内內 "
        "个個 这這 里裡 为為 与與 对對 无無 数數 张張 将將 应應 该該 还還 进進 "
        "马馬 点點 鸡雞 亏虧 气氣 衅釁 贪貪 无無 丧喪 兴興 乐樂 欢歡 说說 话話 "
        "吗嗎 呢呢 吧吧 牌牌 玩玩 價价 钱錢 币幣 竞競 赛賽 级級 别別"
    )
    for token in pairs.split():
        if len(token) == 2:
            s = s.replace(token[0], token[1])
    return s


def items_matching(
    items: Iterable[TextItem],
    needles: Sequence[str],
    x0: Optional[float] = None,
    y0: Optional[float] = None,
    x1: Optional[float] = None,
    y1: Optional[float] = None,
) -> List[TextItem]:
    out = []
    for it in items:
        t = compact(it.text)
        if not any(n in t for n in needles):
            continue
        if x0 is not None and it.cx < x0:
            continue
        if x1 is not None and it.cx > x1:
            continue
        if y0 is not None and it.cy < y0:
            continue
        if y1 is not None and it.cy > y1:
            continue
        out.append(it)
    return out


def joined_text(items: Iterable[TextItem]) -> str:
    return " ".join(compact(it.text) for it in items)


_AMOUNT_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KMB]?)", re.IGNORECASE)
_AMOUNT_ONLY_RE = re.compile(r"^[^\u4e00-\u9fffA-Za-z0-9]*([0-9][0-9,]*(?:\.[0-9]+)?)([KMB]?)[^\u4e00-\u9fffA-Za-z0-9]*$", re.IGNORECASE)


def _to_number(num: str, unit: str) -> float:
    value = float(num.replace(",", ""))
    unit = (unit or "").upper()
    if unit == "K":
        value *= 1_000
    elif unit == "M":
        value *= 1_000_000
    elif unit == "B":
        value *= 1_000_000_000
    return value


def parse_amount_text(text: str) -> Optional[float]:
    """Extract the last number/amount token from a mixed OCR string."""
    t = compact(text).replace(",", "")
    matches = list(_AMOUNT_RE.finditer(t))
    if not matches:
        return None
    m = matches[-1]
    return _to_number(m.group(1), m.group(2))


def amount_only(text: str) -> Optional[float]:
    """Return a value only for OCR strings that are pure amount labels."""
    t = compact(text)
    m = _AMOUNT_ONLY_RE.fullmatch(t)
    if not m:
        return None
    # A string like "跟注1.84M" has CJK characters before the number, which the
    # leading [^\w]* part cannot consume, so it will not match.
    return _to_number(m.group(1), m.group(2))
