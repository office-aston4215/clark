import pytest

from clark.voice.sentences import Splitter


def split(*pieces):
    s = Splitter()
    out = [x for p in pieces for x in s.feed(p)]
    return out + s.close()


def test_number_does_not_split():
    assert split("3.5도입니다. 네.") == ["3.5도입니다.", "네."]


def test_split_streamed_in_pieces():
    assert split("안녕", "하세요. 반갑", "습니다! 네", "? ") == ["안녕하세요.", "반갑습니다!", "네?"]
    assert split("a.", "5 is it. ok") == ["a.5 is it.", "ok"]


def test_ellipsis_inside_does_not_split_and_empties_dropped():
    assert split("음... 그래요. ", "\n\n", "끝\n") == ["음... 그래요.", "끝"]
    assert split("잠깐…", " 네。") == ["잠깐…", "네。"]


def test_decimal_with_thousands_separator():
    assert split("1,000.50 원. 네") == ["1,000.50 원.", "네"]


FIRST = "오늘 날씨는, 맑고 따뜻해요. 내일은, 비가 와요. "


def split_first(*pieces):
    s = Splitter(first_clause=True)
    out = [x for p in pieces for x in s.feed(p)]
    return out + s.close()


def test_first_clause_cuts_at_first_comma_only():
    assert split_first(FIRST) == ["오늘 날씨는,", "맑고 따뜻해요.", "내일은, 비가 와요."]


def test_first_clause_streamed_in_single_characters():
    assert split_first(*FIRST) == ["오늘 날씨는,", "맑고 따뜻해요.", "내일은, 비가 와요."]


def test_first_clause_needs_four_letters_or_digits_before_comma():
    assert split_first("네, 알겠습니다. ") == ["네, 알겠습니다."]
    assert split_first("1,000원이에요. ") == ["1,000원이에요."]


def test_default_splitter_ignores_commas():
    assert split(FIRST) == ["오늘 날씨는, 맑고 따뜻해요.", "내일은, 비가 와요."]


def fed(*pieces, first_clause=False):
    """What each piece completes, without the end of the text (a tool call or the database may hold that for long)."""
    s = Splitter(first_clause=first_clause)
    return [s.feed(p) for p in pieces]


@pytest.mark.parametrize("said", ["네, 찾아볼게요.", "네.", "뭐라고요?", "좋아요!", "잠깐만요…", "그렇습니다."])
def test_a_korean_sentence_end_does_not_wait_for_the_next_piece(said):
    assert fed(said) == [[said]]


@pytest.mark.parametrize(
    "piece",
    [
        "3.",
        "버전 2.",
        "문서.",
        "a.",
        "Really?",
        "음...",
        "그런데요..",
        '그가 "좋아요.',
        "(아마 맞아요.",
        "그는 “가요?",
        "1,",
    ],
)
def test_an_end_that_may_go_on_still_waits(piece):
    assert fed(piece) == [[]]


def test_what_goes_on_after_an_early_end_is_no_sentence_of_its_own():
    assert fed("정말요?", "!", " 네, 그래요.") == [["정말요?"], [], ["네, 그래요."]]
    assert split("좋아요.", ".", ". 가요.") == ["좋아요.", "가요."]
    assert split("좋아요.", '"') == ["좋아요."]
