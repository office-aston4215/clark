import io

import pytest
from PIL import Image

from clark.screen import capture


def _decode(jpeg: bytes) -> Image.Image:
    assert jpeg[:3] == b"\xff\xd8\xff"  # JPEG, as the phone sends
    im = Image.open(io.BytesIO(jpeg))
    assert im.format == "JPEG" and im.mode == "RGB"
    return im


def _near(pixel, want, tol=6):
    return all(abs(a - b) <= tol for a, b in zip(pixel, want))


def test_screenshot_width_capped_only_by_scale(monkeypatch):
    grabs = []

    def grab(left, top, w, h, tw, th):
        grabs.append((w, h, tw, th))
        return bytes([10, 20, 30, 255]) * (tw * th)  # B, G, R, X

    monkeypatch.setattr(capture, "_grab", grab)
    monkeypatch.setattr(capture, "_foreground_rect", lambda: (0, 0, 2560, 1440))
    monkeypatch.setattr(capture, "_monitor_rects", lambda: [((0, 0, 2560, 1440), True)])
    jpeg, cap = capture.screenshot(max_width=1280)
    scale = cap.scale
    im = _decode(jpeg)
    assert (*im.size, scale) == (1280, 720, 0.5) and grabs[-1] == (2560, 1440, 1280, 720)
    assert _near(im.getpixel((0, 0)), (30, 20, 10))  # B, G, R, X in; R, G, B out

    monkeypatch.setattr(capture, "_foreground_rect", lambda: (0, 0, 1024, 768))
    monkeypatch.setattr(capture, "_monitor_rects", lambda: [((0, 0, 1024, 768), True)])
    jpeg, cap = capture.screenshot(max_width=1280)
    scale = cap.scale
    assert _decode(jpeg).size == (1024, 768) and scale == 1.0  # narrower than the cap: never shrunk


@pytest.mark.screen
def test_screenshot_of_the_real_screen():
    jpeg, cap = capture.screenshot()
    w, _h = _decode(jpeg).size
    assert 0 < w <= 1280 and 0 < cap.scale <= 1


def test_jpeg_encoded():
    """`_encode` turns the GDI grab (B, G, R, X rows) into a JPEG at the phone's quality (90)."""
    w, h = 16, 8
    jpeg = capture._encode(bytes([10, 20, 30, 255]) * (w * h), w, h)
    im = _decode(jpeg)
    assert im.size == (w, h) and _near(im.getpixel((3, 3)), (30, 20, 10))
    assert im.quantization[0][:4] == [3, 2, 2, 3]  # the luminance table libjpeg writes for quality 90


LEFT, PRIMARY, RIGHT = (-1920, 0, 0, 1080), (0, 0, 1920, 1080), (1920, -200, 3840, 880)


def two_monitors(monkeypatch, foreground=PRIMARY):
    grabs = []
    monkeypatch.setattr(capture, "_monitor_rects", lambda: [(RIGHT, False), (LEFT, False), (PRIMARY, True)])
    monkeypatch.setattr(capture, "_foreground_rect", lambda: foreground)
    monkeypatch.setattr(capture.win32, "virtual_screen", lambda: (-1920, -200, 3840, 1080))
    monkeypatch.setattr(capture, "_grab", lambda *a: grabs.append(a) or bytes(4 * a[4] * a[5]))
    return grabs


def test_monitor_order_primary_first(monkeypatch):
    two_monitors(monkeypatch)
    assert capture.monitors() == [PRIMARY, LEFT, RIGHT]  # primary, then by (left, top)


def test_default_capture_is_foreground_monitor(monkeypatch):
    grabs = two_monitors(monkeypatch, foreground=RIGHT)
    _, cap = capture.screenshot()
    assert grabs[-1][:4] == (1920, -200, 1920, 1080) and (cap.left, cap.top) == (1920, -200)
    assert capture.index_of(RIGHT) == 2


def test_negative_left_monitor(monkeypatch):
    grabs = two_monitors(monkeypatch)
    _, cap = capture.screenshot(monitor=1)
    assert (cap.left, cap.top) == (-1920, 0) and grabs[-1][:2] == (-1920, 0)


def test_all_is_virtual_screen(monkeypatch):
    grabs = two_monitors(monkeypatch)
    _, cap = capture.screenshot("all")
    assert grabs[-1][:4] == (-1920, -200, 5760, 1280) and (cap.left, cap.top) == (-1920, -200)
    assert cap.scale == 1280 / 5760


def test_unknown_monitor_is_refused_by_name(monkeypatch):
    two_monitors(monkeypatch)
    with pytest.raises(capture.UnknownMonitor, match="monitor 3.*0 to 2"):
        capture.screenshot(monitor=3)
