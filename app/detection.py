"""Disclosure-script detection over the first N seconds of a transcript.

The rule from the work order: when the consent method is ``verbal_recorded`` the
transcript must contain the disclosure wording ("本次沟通将录音 / 用于整理纪要 /
对方已同意") inside the first 120 seconds; otherwise the task is suspended.  This
module is pure: it takes segments + a keyword list + a window and returns what it
found, which keeps it unit-testable and independent of the database.

Segment shape: ``{"start_ms": int, "end_ms": int, "text": str}`` (milliseconds,
because 120 s boundaries matter and seconds-as-float invites rounding bugs).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

DEFAULT_WINDOW_SECONDS = 120


@dataclass(frozen=True)
class DisclosureHit:
    keyword: str
    segment_index: int
    # 段首毫秒 + 关键词在句中的字符偏移，只是定位原句的提示，不是精确发音时间
    at_ms: int
    text: str

    def as_dict(self) -> dict[str, Any]:
        return {"keyword": self.keyword, "segment_index": self.segment_index,
                "at_ms": self.at_ms, "text": self.text}


@dataclass(frozen=True)
class DetectionResult:
    found: bool
    hits: list[DisclosureHit] = field(default_factory=list)
    window_seconds: int = DEFAULT_WINDOW_SECONDS
    scanned_segments: int = 0
    scanned_chars: int = 0
    reason: str | None = None

    @property
    def first(self) -> DisclosureHit | None:
        return self.hits[0] if self.hits else None

    def as_dict(self) -> dict[str, Any]:
        return {"found": self.found, "hits": [h.as_dict() for h in self.hits],
                "window_seconds": self.window_seconds,
                "scanned_segments": self.scanned_segments,
                "scanned_chars": self.scanned_chars, "reason": self.reason}


def normalize_keywords(keywords: Iterable[str]) -> tuple[str, ...]:
    """Trim, drop empties, de-duplicate case-insensitively, keep declaration order."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in keywords:
        word = str(raw).strip()
        if not word:
            continue
        folded = word.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        out.append(word)
    return tuple(out)


def _segment_view(segment: Any, index: int) -> tuple[int, str]:
    if not isinstance(segment, dict):
        raise ValueError(f"segment #{index} must be an object, got {type(segment).__name__}")
    start = segment.get("start_ms", 0)
    try:
        start_ms = int(start)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"segment #{index} start_ms must be an integer") from exc
    if start_ms < 0:
        raise ValueError(f"segment #{index} start_ms must be >= 0")
    return start_ms, str(segment.get("text") or "")


def detect_disclosure(segments: Sequence[dict], *, keywords: Sequence[str],
                      window_seconds: int = DEFAULT_WINDOW_SECONDS) -> DetectionResult:
    """Scan ``[0, window_seconds)`` for any keyword.

    A segment that *starts* at or after the window end is not scanned: "前 120 秒
    出现告知话术" is about when the words were spoken, not when the ASR happened
    to split the sentence.  A segment that starts inside the window is scanned in
    full - clipping mid-sentence would hide "…用于整理纪要" split across 119.8 s.
    """
    words = normalize_keywords(keywords)
    if window_seconds <= 0:
        raise ValueError("window_seconds must be > 0")
    if not words:
        raise ValueError("at least one keyword is required")
    window_ms = window_seconds * 1000

    ordered = sorted(
        ((_segment_view(seg, i), i) for i, seg in enumerate(segments)),
        key=lambda pair: (pair[0][0], pair[1]))

    hits: list[DisclosureHit] = []
    scanned = 0
    chars = 0
    for (start_ms, text), index in ordered:
        if start_ms >= window_ms:
            break
        scanned += 1
        chars += len(text)
        folded = text.casefold()
        for word in words:
            position = folded.find(word.casefold())
            if position >= 0:
                # 记录字符位置而不是段首时间：复核时能直接跳到具体那句话
                hits.append(DisclosureHit(keyword=word, segment_index=index,
                                          at_ms=start_ms + position, text=text))
                break
        if hits:
            break

    if hits:
        return DetectionResult(found=True, hits=hits, window_seconds=window_seconds,
                               scanned_segments=scanned, scanned_chars=chars)
    reason = "NO_SEGMENTS_IN_WINDOW" if scanned == 0 else "NO_KEYWORD_IN_WINDOW"
    return DetectionResult(found=False, window_seconds=window_seconds,
                           scanned_segments=scanned, scanned_chars=chars, reason=reason)
