"""纯函数层：前 N 秒告知话术检测的边界与容错。"""
from __future__ import annotations

import pytest

from app.detection import detect_disclosure, normalize_keywords

KEYWORDS = ("录音", "记录", "同意", "纪要")


def seg(start_ms: int, text: str) -> dict:
    return {"start_ms": start_ms, "end_ms": start_ms + 4000, "text": text}


def test_finds_keyword_inside_the_window():
    result = detect_disclosure([seg(0, "您好。"), seg(12_000, "本次沟通我会录音，用于整理纪要。")],
                               keywords=KEYWORDS, window_seconds=120)
    assert result.found is True
    assert result.first is not None
    assert result.first.keyword == "录音"
    assert result.first.segment_index == 1
    # 段首 12 秒 + 「本次沟通我会」6 个字符
    assert result.first.at_ms == 12_006
    assert result.reason is None


def test_at_ms_points_at_the_character_not_the_segment_start():
    result = detect_disclosure([seg(1_000, "先说明：本次会做记录。")],
                               keywords=KEYWORDS, window_seconds=120)
    # "先说明：本次会做" 共 8 个字符，关键词落在这里
    assert result.first is not None
    assert result.first.at_ms == 1_000 + 8


def test_keyword_after_the_window_is_ignored():
    result = detect_disclosure([seg(0, "您好。"), seg(300_000, "本次沟通我会录音。")],
                               keywords=KEYWORDS, window_seconds=120)
    assert result.found is False
    assert result.reason == "NO_KEYWORD_IN_WINDOW"
    assert result.scanned_segments == 1


def test_segment_starting_exactly_at_window_end_is_excluded():
    result = detect_disclosure([seg(120_000, "本次沟通我会录音。")],
                               keywords=KEYWORDS, window_seconds=120)
    assert result.found is False
    assert result.scanned_segments == 0
    assert result.reason == "NO_SEGMENTS_IN_WINDOW"


def test_segment_starting_one_second_inside_is_included():
    result = detect_disclosure([seg(119_000, "本次沟通我会录音。")],
                               keywords=KEYWORDS, window_seconds=120)
    assert result.found is True


def test_window_is_configurable():
    segments = [seg(4_000, "本次沟通我会录音。")]
    assert detect_disclosure(segments, keywords=KEYWORDS, window_seconds=3).found is False
    assert detect_disclosure(segments, keywords=KEYWORDS, window_seconds=5).found is True


def test_latin_keywords_are_case_insensitive():
    result = detect_disclosure([seg(0, "This call is Being recorded for the minutes.")],
                               keywords=("being recorded",), window_seconds=120)
    assert result.found is True
    assert result.first is not None
    assert result.first.keyword == "being recorded"


def test_first_matching_keyword_wins_and_hits_stop_early():
    result = detect_disclosure([seg(1_000, "本次沟通我会录音，也会做记录。")],
                               keywords=("记录", "录音"), window_seconds=120)
    assert result.first is not None
    # 同一条消息里只取第一个命中的词；词序按调用方给的顺序
    assert result.first.keyword == "记录"


def test_unordered_segments_are_sorted_before_scanning():
    result = detect_disclosure([seg(30_000, "我们聊业务。"), seg(2_000, "本次沟通我会录音。")],
                               keywords=KEYWORDS, window_seconds=120)
    assert result.found is True
    assert result.first is not None
    assert result.first.segment_index == 1


def test_empty_segments_yield_no_segments_reason():
    result = detect_disclosure([], keywords=KEYWORDS, window_seconds=120)
    assert result.found is False
    assert result.reason == "NO_SEGMENTS_IN_WINDOW"
    assert result.as_dict()["hits"] == []


def test_blank_text_is_scanned_but_never_matches():
    result = detect_disclosure([seg(0, "   ")], keywords=KEYWORDS, window_seconds=120)
    assert result.found is False
    assert result.scanned_segments == 1


def test_empty_keyword_list_is_a_programming_error():
    with pytest.raises(ValueError):
        detect_disclosure([seg(0, "x")], keywords=(), window_seconds=120)


def test_non_positive_window_is_a_programming_error():
    with pytest.raises(ValueError):
        detect_disclosure([seg(0, "x")], keywords=KEYWORDS, window_seconds=0)


def test_malformed_segment_is_rejected_loudly():
    with pytest.raises(ValueError):
        detect_disclosure(["not-an-object"], keywords=KEYWORDS)
    with pytest.raises(ValueError):
        detect_disclosure([{"start_ms": "later", "text": "x"}], keywords=KEYWORDS)
    with pytest.raises(ValueError):
        detect_disclosure([{"start_ms": -1, "text": "x"}], keywords=KEYWORDS)


def test_normalize_keywords_trims_and_dedupes_case_insensitively():
    assert normalize_keywords([" 录音 ", "录音", "", "RECORD", "record", "纪要"]) == (
        "录音", "RECORD", "纪要")


def test_result_serialises_for_the_audit_detail():
    result = detect_disclosure([seg(0, "本次沟通我会录音。")], keywords=KEYWORDS)
    payload = result.as_dict()
    assert payload["found"] is True
    assert payload["window_seconds"] == 120
    assert payload["hits"][0]["keyword"] == "录音"
