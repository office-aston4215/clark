from clark.screen import pip, uia, win32


def test_pip_restore_returns_rects(monkeypatch):
    rects = {1: (100, 200, 500, 425), 2: (0, 0, 800, 600), 3: (10, 10, 50, 50)}
    windows = {1: ("Picture in picture", "chrome"), 2: ("Picture in picture", "notepad"), 3: ("PIP 모드", "msedge")}
    monkeypatch.setattr(pip.win32, "visible_windows", lambda: list(windows))
    monkeypatch.setattr(uia, "_title", lambda h: windows[h][0])
    monkeypatch.setattr(uia, "app_of", lambda h: windows[h][1])
    monkeypatch.setattr(pip, "_rect", lambda h: rects[h])
    monkeypatch.setattr(pip, "_far", lambda: (5000, 0))

    def move(h, rect):
        rects[h] = rect
        return True

    monkeypatch.setattr(pip, "_move", move)
    before = dict(rects)
    stashed = pip.stash()
    assert [s.hwnd for s in stashed] == [1, 3]  # a notepad window with that title is not a browser's PIP
    assert rects[1][0] >= 5000 and rects[3][0] >= 5000 and rects[2] == before[2]
    assert rects[1][2] - rects[1][0] == 400  # moved, not resized
    pip.restore(stashed)
    assert rects == before


def test_top_windows_are_the_foreground_the_taskbar_and_menus(monkeypatch):
    """Of the other visible windows only menus (class #32768) are read: never the border or another app's window,
    and not a window whose class cannot be read. Each handle once."""
    classes = {1: "Notepad", 2: "ClarkBorder", 3: "#32768", 5: None, 6: "Shell_TrayWnd"}
    user32 = win32.user32()

    def class_name(h, buf, n):
        if classes[h] is None:
            return 0  # failed: the buffer is untouched
        buf.value = classes[h]
        return len(classes[h])

    monkeypatch.setattr(win32, "visible_windows", lambda: list(classes))
    monkeypatch.setattr(user32, "GetForegroundWindow", lambda: 1, raising=False)
    monkeypatch.setattr(user32, "FindWindowW", lambda *a: 6, raising=False)
    monkeypatch.setattr(user32, "GetClassNameW", class_name, raising=False)
    monkeypatch.setattr(uia, "is_pip", lambda h: False)
    assert uia._top_windows() == [1, 6, 3]


def test_pip_window_left_out_of_the_tree(monkeypatch):
    monkeypatch.setattr(uia, "_title", lambda h: {1: "Picture in picture", 2: "화면 속 화면"}.get(h, "x"))
    monkeypatch.setattr(uia, "app_of", lambda h: "chrome")
    assert uia.is_pip(1) and uia.is_pip(2) and not uia.is_pip(3)


def test_pip_unmovable_closed_not_restored(monkeypatch):
    windows = {1: ("Picture in picture", "chrome"), 3: ("Picture in picture", "msedge")}
    monkeypatch.setattr(pip.win32, "visible_windows", lambda: list(windows))
    monkeypatch.setattr(uia, "_title", lambda h: windows[h][0])
    monkeypatch.setattr(uia, "app_of", lambda h: windows[h][1])
    monkeypatch.setattr(pip, "_rect", lambda h: (0, 0, 400, 225))
    monkeypatch.setattr(pip, "_far", lambda: (5000, 0))
    monkeypatch.setattr(pip, "_move", lambda h, rect: h != 3)  # the second one cannot be moved
    closed = []
    monkeypatch.setattr(pip, "_close", closed.append, raising=False)
    assert [s.hwnd for s in pip.stash()] == [1]
    assert closed == [3]
