from urllib.parse import quote_plus

from clark.browser.downloads import file_name, free_path
from clark.browser.redact import Redactor, hide_fields


def test_every_written_form_goes():
    r = Redactor()
    assert r.clean("nothing yet") == "nothing yet"
    r.add('a"b c&é', "password")
    for text in ('a"b c&é', 'a\\"b c&é', "?p=" + quote_plus('a"b c&é'), "?p=a%22b%20c%26%C3%A9"):
        assert r.clean(f"x {text} y").endswith("[hidden] y"), text


def test_a_user_name_goes_as_a_word_only():
    r = Redactor()
    r.add("kim", "user")
    assert r.clean("kim: kimchi, kim@kim.kr") == "[hidden]: kimchi, [hidden]@[hidden].kr"
    r.add("kim", "password")  # the same text as a password goes everywhere
    assert r.clean("kimchi") == "[hidden]chi"


def test_only_the_fields_lines_are_emptied():
    page = '- textbox "Code" [ref=e4]: "1"\n- textbox "P" [ref=e5]:\n  - /placeholder: 1\n  - text: s x\n- paragraph: 1 of 12'
    assert hide_fields(page, ["1", "s  x"]) == (
        '- textbox "Code" [ref=e4]: [hidden]\n- textbox "P" [ref=e5]:\n  - /placeholder: 1\n  - text: [hidden]\n- paragraph: 1 of 12'
    )
    assert hide_fields(page, []) == page


def test_file_names(tmp_path):
    assert file_name("..\\..\\a/b.txt") == "_.._a_b.txt"
    assert file_name("CON.txt") == "_CON.txt" and file_name(" .. ") == "_"
    (tmp_path / "a.txt").touch()
    assert free_path(tmp_path, "a.txt").name == "a (2).txt"
