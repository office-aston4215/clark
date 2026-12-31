"""clark.common.files: the path rules and the operations under a list of allowed folders. Only tmp_path files are
touched; the shell call is patched except in the one real-bin test, which recycles a file it created itself."""

import _winapi
import ctypes
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

import pytest

from clark.common import files, hosted
from clark.device import link as device
from clark.protocol.contracts import FileRequest, FileResult


def test_page_far_offset_in_chunks(tmp_path):
    f = tmp_path / "big.txt"
    f.write_text("a" * 3_000_000 + "END", encoding="utf-8")
    assert files.page(f, 3_000_000) == ("END", None)


def test_page_huge_offset_returns_promptly(tmp_path):
    f = tmp_path / "small.txt"
    f.write_text("abc", encoding="utf-8")
    started = time.monotonic()
    assert files.page(f, 10**15) == ("", None)
    assert time.monotonic() - started < 2


def test_page_gives_the_next_offset(tmp_path):
    f = tmp_path / "big.txt"
    f.write_text("a" * (files.FILE_READ_PAGE + 5), encoding="utf-8")
    assert files.page(f, 0)[1] == files.FILE_READ_PAGE
    assert files.page(f, files.FILE_READ_PAGE) == ("aaaaa", None)


def test_dotdot_escape_refused(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(files.PathRefused, match="is outside permissions.paths"):
        files.inside(str(root / ".." / "x.txt"), [str(root)])
    assert files.inside(str(root / "a" / ".." / "x.txt"), [str(root)]) == (root / "x.txt").resolve()


def test_sibling_prefix_is_outside(tmp_path):
    (tmp_path / "root").mkdir()
    with pytest.raises(files.PathRefused):
        files.inside(str(tmp_path / "root2" / "x"), [str(tmp_path / "root")])


def test_junction_escape_refused(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "s.txt").write_text("secret")
    _winapi.CreateJunction(str(outside), str(root / "link"))
    with pytest.raises(files.PathRefused):
        files.inside(str(root / "link" / "s.txt"), [str(root)])


def test_long_prefix_and_short_name_and_case(tmp_path):
    root = tmp_path / "A Long Folder Name"
    root.mkdir()
    f = root / "Some Long File.txt"
    f.write_text("x")
    want = files.inside(str(f), [str(root)])
    assert files.inside("\\\\?\\" + str(f), [str(root)]) == want
    assert files.inside(str(f).upper(), [str(root).lower()]) is not None
    buf = ctypes.create_unicode_buffer(500)
    if ctypes.windll.kernel32.GetShortPathNameW(str(f), buf, 500):  # 8.3 names may be off on this volume
        assert os.path.normcase(files.inside(buf.value, [str(root)])) == os.path.normcase(want)


def test_other_drive_is_refused_not_a_crash(tmp_path):
    other = "Z:\\" if not str(tmp_path).upper().startswith("Z") else "Y:\\"
    with pytest.raises(files.PathRefused):
        files.inside(other + "x.txt", [str(tmp_path)])


def test_drive_root_allowed(tmp_path):
    drive = os.path.splitdrive(str(tmp_path))[0] + "\\"
    assert files.inside(str(tmp_path / "x.txt"), [drive]) == (tmp_path / "x.txt").resolve()


def test_recycle_folder_without_bin_is_removed(tmp_path, monkeypatch):
    d = tmp_path / "d"
    (d / "s").mkdir(parents=True)
    monkeypatch.setattr(files, "_bin_items", lambda p: None)
    assert files.recycle(d) == "no_bin"
    assert not d.exists()


def test_recycle_real_bin_outcome_is_truthful(tmp_path):
    f = tmp_path / "clark-task10-scratch.txt"
    f.write_text("scratch")
    before = files._bin_items(f)
    recycled = files.recycle(f)
    assert not f.exists()  # either way the file is gone; the return value says how
    assert recycled == ("recycled" if files._bin_items(f) > before else "unconfirmed")


def _shell(monkeypatch, fn):
    class Win:
        class shell32:
            SHFileOperationW = staticmethod(fn)

    monkeypatch.setattr(files.ctypes, "windll", Win(), raising=False)
    monkeypatch.setattr(files, "_bin_items", lambda p: 5)


def test_no_flag_can_make_the_shell_ask(tmp_path, monkeypatch):
    """I5: FOF_WANTNUKEWARNING would put a dialog on the owner's desktop for an item the bin cannot take."""
    f = tmp_path / "big.bin"
    f.write_text("x")
    seen = []

    def shell(ref):
        seen.append(ref._obj.fFlags)
        f.unlink()
        return 0

    _shell(monkeypatch, shell)
    assert files.recycle(f) == "unconfirmed"  # F18: gone, the bin did not grow: maybe deleted for good
    assert not seen[0] & 0x4000 and seen[0] & files.FOF_NOCONFIRMATION
    assert seen[0] & files.FOF_ALLOWUNDO  # without it the shell never uses the bin


def test_shell_failure_deletes_permanently(tmp_path, monkeypatch):
    f = tmp_path / "locked.txt"
    f.write_text("x")
    _shell(monkeypatch, lambda ref: 0x20)
    assert files.recycle(f) == "shell_error"
    assert not f.exists()


def test_permanent_delete_failure_says_what_is_left(tmp_path, monkeypatch):
    f = tmp_path / "stuck.txt"
    f.write_text("x")
    _shell(monkeypatch, lambda ref: 0x20)

    def boom(p):
        raise PermissionError("locked")

    monkeypatch.setattr(files.os, "remove", boom)
    with pytest.raises(OSError, match="could not be deleted.*still there"):
        files.recycle(f)
    assert f.exists()


def test_aborted_with_nonzero_code_is_deleted_permanently(tmp_path, monkeypatch):
    f = tmp_path / "f.txt"
    f.write_text("x")

    def shell(ref):
        ref._obj.fAnyOperationsAborted = True
        return 0x75

    _shell(monkeypatch, shell)
    assert files.recycle(f) == "shell_error"
    assert not f.exists()


def run(op, args, *roots):
    return files.answer(op, args, [str(r) for r in roots])


def test_whole_read_gives_its_sha256_and_a_page_does_not(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("héllo", encoding="utf-8")
    ok, data, code = run("read", {"path": str(f)}, tmp_path)
    assert (ok, code) == (True, None)
    assert data == {"text": "héllo", "next": None, "sha256": hashlib.sha256("héllo".encode()).hexdigest()}
    big = tmp_path / "big.txt"
    big.write_text("a" * (files.FILE_READ_PAGE + 1), encoding="utf-8")
    assert run("read", {"path": str(big)}, tmp_path)[1]["sha256"] is None
    assert run("read", {"path": str(f), "offset": 1}, tmp_path)[1]["sha256"] is None


def test_write_replaces_only_with_the_current_sha256(tmp_path):
    f = tmp_path / "d" / "n.txt"
    ok, data, _ = run("write", {"path": str(f), "content": "one"}, tmp_path)
    assert ok and data == {"path": str(f.resolve()), "chars": 3, "sha256": hashlib.sha256(b"one").hexdigest()}
    assert run("write", {"path": str(f), "content": "two"}, tmp_path)[2] == "exists"
    assert run("write", {"path": str(f), "content": "two", "expected_sha256": "0" * 64}, tmp_path)[2] == "changed"
    assert f.read_text() == "one"
    ok, data, _ = run(
        "write", {"path": str(f), "content": "two", "expected_sha256": hashlib.sha256(b"one").hexdigest()}, tmp_path
    )
    assert ok and f.read_text() == "two"
    assert run("write", {"path": str(f), "content": "!", "append": True}, tmp_path)[0] and f.read_text() == "two!"
    gone = tmp_path / "gone.txt"
    assert run("write", {"path": str(gone), "content": "x", "expected_sha256": "0" * 64}, tmp_path)[2] == "changed"
    assert not gone.exists()


def test_copy_never_overwrites(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "d" / "s").mkdir(parents=True)
    (tmp_path / "d" / "s" / "f.txt").write_text("f")
    ok, _, _ = run("copy", {"src": str(tmp_path / "a.txt"), "dst": str(tmp_path / "b.txt")}, tmp_path)
    assert ok and (tmp_path / "b.txt").read_text() == "a"
    (tmp_path / "a.txt").write_text("changed")
    assert run("copy", {"src": str(tmp_path / "a.txt"), "dst": str(tmp_path / "b.txt")}, tmp_path)[2] == "exists"
    assert (tmp_path / "b.txt").read_text() == "a"
    assert run("copy", {"src": str(tmp_path / "d"), "dst": str(tmp_path / "e")}, tmp_path)[0]
    assert (tmp_path / "e" / "s" / "f.txt").read_text() == "f"


def test_search_is_recursive_case_folded_and_stays_inside(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    outside.mkdir()
    (root / "A.TXT").write_text("a")
    (root / "sub" / "b.txt").write_text("b")
    (root / "c.md").write_text("c")
    (outside / "secret.txt").write_text("s")
    _winapi.CreateJunction(str(outside), str(root / "link"))
    ok, data, _ = run("search", {"path": str(root), "glob": "*.txt"}, root)
    assert ok and data == {
        "matches": sorted([str((root / "A.TXT").resolve()), str((root / "sub" / "b.txt").resolve())])
    }
    assert run("search", {"path": str(root), "glob": "sub/*.txt"}, root)[2] == "invalid_arguments"


def test_list_gives_size_and_time_and_mkdir_makes_parents(tmp_path):
    assert run("mkdir", {"path": str(tmp_path / "x" / "y")}, tmp_path) == (
        True,
        {"path": str((tmp_path / "x" / "y").resolve())},
        None,
    )
    (tmp_path / "f.txt").write_text("abc")
    _, data, _ = run("list", {"path": str(tmp_path)}, tmp_path)
    (file, folder) = data["entries"]  # sorted by name
    assert folder["name"] == "x" and folder["dir"] and folder["size"] is None
    assert file["name"] == "f.txt" and file["size"] == 3 and file["modified"].endswith("Z")


def test_refusals_are_data_not_exceptions(tmp_path):
    assert run("read", {}, tmp_path) == (False, {"error": "Missing argument 'path'."}, "invalid_arguments")
    assert run("read", {"path": 5}, tmp_path)[2] == "invalid_arguments"
    assert run("read", {"path": str(tmp_path.parent / "x")}, tmp_path)[2] == "path_refused"
    assert run("read", {"path": str(tmp_path / "missing")}, tmp_path)[2] == "os_error"
    (tmp_path / "f").write_text("x")
    (tmp_path / "g").write_text("y")
    assert run("move", {"src": str(tmp_path / "f"), "dst": str(tmp_path / "g")}, tmp_path)[2] == "exists"
    assert run("delete", {"path": str(tmp_path)}, tmp_path)[2] == "path_refused"


def test_copy_into_itself_is_refused_before_anything_is_made(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f.txt").write_text("f")
    for dst in (tmp_path / "d" / "in", tmp_path / "d" / "a" / "b"):
        assert run("copy", {"src": str(tmp_path / "d"), "dst": str(dst)}, tmp_path)[2] == "refused"
    assert sorted(p.name for p in (tmp_path / "d").iterdir()) == ["f.txt"]
    assert run("copy", {"src": str(tmp_path / "d"), "dst": str(tmp_path / "d")}, tmp_path)[2] == "exists"
    (tmp_path / "dd").mkdir()  # a sibling sharing the prefix is not inside
    assert run("copy", {"src": str(tmp_path / "d"), "dst": str(tmp_path / "dd" / "c")}, tmp_path)[0]


def test_answer_never_raises(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RecursionError

    monkeypatch.setitem(files.OPS, "mkdir", (("path",), boom))
    assert run("mkdir", {"path": str(tmp_path / "x")}, tmp_path)[2] == "os_error"


def test_unencodable_content_leaves_a_guarded_file_alone(tmp_path):
    f = tmp_path / "g.txt"
    f.write_text("keep")
    sha = hashlib.sha256(b"keep").hexdigest()
    assert (
        run("write", {"path": str(f), "content": "x\ud800", "expected_sha256": sha}, tmp_path)[2] == "invalid_arguments"
    )
    assert run("write", {"path": str(f), "content": "x\ud800", "append": True}, tmp_path)[2] == "invalid_arguments"
    assert f.read_text() == "keep"


def test_read_hashes_the_bytes_it_shows_and_mkdir_refuses_a_file(tmp_path):
    f = tmp_path / "b.txt"
    f.write_bytes(b"a\xffb")
    data = run("read", {"path": str(f)}, tmp_path)[1]
    assert data["text"] == "a�b" and data["sha256"] == hashlib.sha256(b"a\xffb").hexdigest()
    assert run("mkdir", {"path": str(f)}, tmp_path)[2] == "exists"


async def test_the_device_app_answers_a_file_request_through_the_outbox(tmp_path):
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    config = {
        "url": "ws://127.0.0.1:1/devices",
        "device_id": str(uuid.uuid4()),
        "name": "test laptop",
        "hosted_url": "https://example.supabase.co",
        "publishable_key": "pk",
    }
    app = device.Device(config, hosted.Session("t", "r", int(time.time()) + 3600, "u"), on_notify=lambda state: None)
    request = FileRequest(
        request=uuid.uuid4(), op="read", args={"path": str(tmp_path / "a.txt")}, roots=[str(tmp_path)]
    )
    await app._file(request)
    (item,) = app.outbox.items()
    result = FileResult.model_validate_json(item)
    assert (result.request, result.ok, result.data["text"], result.code) == (request.request, True, "hi", None)
    await app._file(
        FileRequest(request=uuid.uuid4(), op="read", args={"path": str(tmp_path.parent)}, roots=[str(tmp_path)])
    )
    assert FileResult.model_validate_json(app.outbox.items()[1]).code == "path_refused"
    assert "files" in device.CAPABILITIES
    on_disk = app.outbox.path.read_text(encoding="utf-8")  # file contents never reach the disk
    assert json.loads(on_disk)["items"] == [] and json.loads(on_disk)["next"] == 3


CASES = json.loads((Path(__file__).parents[4] / "contracts/device/file_cases.json").read_text(encoding="utf-8"))


def _roots(tmp_path, names):
    for name in names:
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return [str(tmp_path / name) for name in names]


def test_the_page_size_is_the_phones():
    assert files.FILE_READ_PAGE == CASES["page"]


@pytest.mark.parametrize("case", CASES["inside"], ids=lambda c: c["name"])
def test_inside_case(case, tmp_path):
    roots = _roots(tmp_path, case["roots"])
    try:
        files.inside(str(tmp_path / case["path"]), roots)
        ok = True
    except files.PathRefused:
        ok = False
    assert ok == case["ok"]


@pytest.mark.parametrize("case", CASES["delete"], ids=lambda c: c["name"])
def test_delete_case(case, tmp_path):
    roots = _roots(tmp_path, case["roots"])
    path = files.inside(str(tmp_path / case["path"]), roots)
    assert (not files._is_root(path, roots) and not files._holds_root(path, roots)) == case["ok"]


@pytest.mark.parametrize("case", CASES["glob"], ids=lambda c: f"{c['glob']} {c['name']}")
def test_glob_case(case):
    assert files.name_match(case["name"], case["glob"]) == case["match"]


def test_failed_replace_leaves_the_file_and_no_temp(tmp_path, monkeypatch):
    f = tmp_path / "n.txt"
    f.write_text("one")

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(files.os, "replace", boom)
    ok, _data, code = run(
        "write", {"path": str(f), "content": "two", "expected_sha256": hashlib.sha256(b"one").hexdigest()}, tmp_path
    )
    assert not ok and code == "os_error" and f.read_text() == "one"
    assert [p.name for p in tmp_path.iterdir()] == ["n.txt"]
