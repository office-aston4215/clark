import pytest

from clark.agent.labels import LabelSplitter, Span


def run(chunks):
    s = LabelSplitter()
    out = []
    for c in chunks:
        out += s.feed(c)
    return out + s.close()


def merged(spans):
    res = []
    for sp in spans:
        if res and res[-1].label == sp.label:
            res[-1] = Span(sp.label, res[-1].text + sp.text)
        else:
            res.append(sp)
    return res


def test_marker_split_across_chunks():
    assert run(["[Rep", "ort] 메일 2건 왔습니다."]) == [Span("report", "메일 2건 왔습니다.")]


def test_unlabelled_prefix_is_internal():
    assert merged(run(["생각 중. [Report] 안녕"])) == [
        Span(None, "생각 중. "),
        Span("report", "안녕"),
    ]


def test_switch_mid_stream():
    assert merged(run(["[Report] 요약입니다.\n[Conversation] 메일이 왔어요."])) == [
        Span("report", "요약입니다.\n"),
        Span("conversation", "메일이 왔어요."),
    ]


def test_bracket_text_not_marker():
    assert merged(run(["[Report] 보기 [참고] 끝 [Rep"])) == [Span("report", "보기 [참고] 끝 [Rep")]


def test_streams_before_sentence_end():
    s = LabelSplitter()
    assert s.feed("[Conversation] 안녕하") == [Span("conversation", "안녕하")]


@pytest.mark.parametrize("sep", [". ", "。 ", "! ", "? ", "\n"])
def test_marker_after_boundary_at_every_split(sep):
    text = f"a{sep}[Report] x{sep}[Conversation] y"
    want = [Span(None, f"a{sep}"), Span("report", f"x{sep}"), Span("conversation", "y")]
    for i in range(len(text) + 1):
        assert merged(run([text[:i], text[i:]])) == want, i


def test_mid_sentence_marker_is_text():
    assert merged(run(["a [Report] b"])) == [Span(None, "a [Report] b")]


def test_consecutive_markers_and_late_whitespace():
    assert merged(run(["[Report][Conversation]", " ", " hi"])) == [Span("conversation", "hi")]


def test_each_marker_starts_a_span():
    spans = run(["[Report] one. [Rep", "ort] two."])
    assert [(s.label, s.text, s.start) for s in spans] == [
        ("report", "one. ", True),
        ("report", "two.", True),
    ]
    assert not run(["[Report] a", "b"])[1].start


def test_report_critical_marker():
    assert run(["Ok. [Report:crit", "ical] Fire."]) == [Span(None, "Ok. "), Span("critical", "Fire.")]


def test_report_high_marker():
    assert run(["[Report:high] Door open."]) == [Span("report_high", "Door open.")]


def test_emergency_is_text_now():
    assert run(["[Emergency] Fire."]) == [Span(None, "[Emergency] Fire.")]


def test_report_high_split_across_chunks():
    assert run(["[Rep", "ort:hi", "gh] x"]) == [Span("report_high", "x")]


def test_report_prefix_then_plain_report():
    assert run(["[Report", "] x"]) == [Span("report", "x")]
