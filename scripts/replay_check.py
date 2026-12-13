"""Replay check: arbitrary transcript in, recomputed answer compared.

    python scripts/replay_check.py                      # built-in corpus (seeded)
    python scripts/replay_check.py --cases-file c.jsonl # third-party cases

Each JSONL line is one case::

    {"segments": [{"start_ms": 12000, "text": "本次沟通我会录音"}],
     "keywords": ["录音", "记录"], "window_seconds": 120,
     "expected": {"found": true, "keyword": "录音", "segment_index": 0}}

``oracle()`` is written from the requirement text alone (scan [0, window), keyword
list de-duplicated in declaration order, earliest segment wins), not by calling the
production function, so the two implementations can disagree.  Exit code 0 means
every case matched; 1 means at least one did not (a diff is printed).
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.detection import detect_disclosure  # noqa: E402

LINES: list[str] = []


def oracle(segments: Sequence[dict], keywords: Iterable[str],
           window_seconds: int) -> dict[str, Any]:
    """Independent answer: earliest segment starting inside [0, window) that
    contains any keyword; first declared keyword wins within one segment."""
    accepted: list[str] = []
    for raw in keywords:
        word = str(raw).strip()
        if word and not any(word.casefold() == seen.casefold() for seen in accepted):
            accepted.append(word)
    limit = window_seconds * 1000
    ordered = sorted(enumerate(segments), key=lambda pair: (int(pair[1].get("start_ms", 0)), pair[0]))
    for index, segment in ordered:
        if int(segment.get("start_ms", 0)) >= limit:
            continue
        text = str(segment.get("text") or "").casefold()
        for word in accepted:
            if word.casefold() in text:
                return {"found": True, "keyword": word, "segment_index": index}
    return {"found": False, "keyword": None, "segment_index": None}


def compare(case: dict) -> tuple[bool, str]:
    result = detect_disclosure(
        case["segments"], keywords=case["keywords"],
        window_seconds=int(case["window_seconds"]))
    got = {
        "found": bool(result.found),
        "keyword": result.first.keyword if result.first else None,
        "segment_index": result.first.segment_index if result.first else None,
    }
    expected = oracle(case["segments"], case["keywords"], int(case["window_seconds"]))
    stated = case.get("expected", expected)
    if got != expected:
        return False, f"production {got} != oracle {expected}"
    if got != stated:
        return False, f"production {got} != stated {stated}"
    return True, ""


def handcrafted() -> list[dict]:
    def case(segments, keywords, window, expected):
        return {"segments": segments, "keywords": keywords,
                "window_seconds": window, "expected": expected}

    return [
        case([], ["录音"], 120, {"found": False, "keyword": None, "segment_index": None}),
        case([{"start_ms": 120000, "text": "本次沟通我会录音"}], ["录音"], 120,
             {"found": False, "keyword": None, "segment_index": None}),
        case([{"start_ms": 119999, "text": "本次沟通我会录音"}], ["录音"], 120,
             {"found": True, "keyword": "录音", "segment_index": 0}),
        case([{"start_ms": 0, "text": "先聊园区招商"}, {"start_ms": 12000, "text": "我会录音"}],
             ["录音"], 120, {"found": True, "keyword": "录音", "segment_index": 1}),
        case([{"start_ms": 5000, "text": "NO DISCLOSURE HERE"}], ["no"], 120,
             {"found": True, "keyword": "no", "segment_index": 0}),
        case([{"start_ms": 3000, "text": "我会录音"}], ["录音", "录音 ", "录音"],
             120, {"found": True, "keyword": "录音", "segment_index": 0}),
        case([{"start_ms": 90000, "text": "我会录音"}, {"start_ms": 1000, "text": "没有"}],
             ["录音"], 120, {"found": True, "keyword": "录音", "segment_index": 0}),
        case([{"start_ms": 1000, "text": None}], ["录音"], 120,
             {"found": False, "keyword": None, "segment_index": None}),
        case([{"start_ms": 31000, "text": "我会录音"}], ["录音"], 30,
             {"found": False, "keyword": None, "segment_index": None}),
        case([{"start_ms": 1000, "text": "先说记录，再说录音"}], ["录音", "记录"], 120,
             {"found": True, "keyword": "录音", "segment_index": 0}),
    ]


def generated(count: int = 200, seed: int = 2577) -> list[dict]:
    rng = random.Random(seed)
    keywords = ["录音", "记录", "同意", "告知", "纪要", "RECORD", "留存"]
    texts = ["本次沟通我会录音", "先聊招商计划", "您是否同意", "已告知对方", "", "no keyword here"]
    cases: list[dict] = []
    for _ in range(count):
        starts = [rng.choice([0, 1, 12000, 119000, 119999, 120000, 120001, 300000])
                  for _ in range(rng.randint(0, 5))]
        segments = [{"start_ms": start, "text": rng.choice(texts)} for start in starts]
        chosen = rng.sample(keywords, rng.randint(1, 3))
        window = rng.choice([30, 60, 120, 300])
        cases.append({"segments": segments, "keywords": chosen, "window_seconds": window})
    return cases


def main() -> int:
    args = sys.argv[1:]
    if "--cases-file" in args:
        path = Path(args[args.index("--cases-file") + 1])
        cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        label = str(path)
    else:
        cases = handcrafted() + generated()
        label = "built-in handcrafted + seeded generated"
    failures = 0
    LINES.extend(["# replay check（任意输入 + 标准答案可复算）",
                  f"cases          : {len(cases)}",
                  f"corpus         : {label}", ""])
    for number, case in enumerate(cases, 1):
        ok, detail = compare(case)
        if not ok:
            failures += 1
            LINES.append(f"FAIL  case {number}: {detail}")
    LINES.append(f"ok             : {len(cases) - failures}")
    LINES.append(f"fail           : {failures}")
    LINES.append("VERDICT        : " + ("ALL OK" if failures == 0 else "MISMATCH"))
    out = ROOT / "evidence" / "replay.txt"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(LINES) + "\n")
    print("\n".join(LINES))
    print(f"\nwrote {out}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
