"""Looking at a window of the person's own desktop reads its pixels where it stands: covered by another window, it is read right and
the active window, the keyboard's focus, the stacking order and the pointer stay as they were."""

import io
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from galaius.desktop.window import CaptureError
from tests.support.desktop import desktop_window
from tests.support.x11_desktop import BLUE, GREEN, RED, Desktop, x_server

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="windows are read one by one on X11 only"),
    pytest.mark.skipif(not all(map(shutil.which, ("Xvfb", "xdotool", "ffmpeg"))), reason="needs Xvfb, xdotool and ffmpeg"),
]


@pytest.fixture(params=[True, False], ids=["compositor", "no compositor"])
def desk(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desktop]:
    with x_server() as name:
        monkeypatch.setenv("DISPLAY", name)
        monkeypatch.delenv("XAUTHORITY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        desktop = Desktop(name, compositor=request.param)
        try:
            yield desktop
        finally:
            desktop.end()


def _colours(png: bytes, *spots: tuple[int, int]) -> list[tuple[int, ...]]:
    picture = Image.open(io.BytesIO(png)).convert("RGB")
    return [picture.getpixel(spot) for spot in spots]


@pytest.mark.parametrize("frame", [0, 24], ids=["bare", "framed"])
def test_a_covered_window_is_read_and_nothing_moves(desk: Desktop, frame: int) -> None:
    under = desk.window(120, 100, 400, 300, RED, GREEN, frame=frame)
    desk.window(60, 50, 700, 600, BLUE, BLUE)
    before = desk.standing()
    png = desktop_window(wid=under, w=400, h=300).capture()
    assert Image.open(io.BytesIO(png)).size == (400, 300)
    assert _colours(png, (0, 0), (150, 150), (399, 299), (99, 99), (100, 100)) == [RED, GREEN, RED, RED, GREEN]
    assert desk.standing() == before


def test_a_covered_window_is_recorded_and_nothing_moves(desk: Desktop, tmp_path: Path) -> None:
    under = desk.window(120, 100, 401, 301, RED, GREEN)
    desk.window(60, 50, 700, 600, BLUE, BLUE)
    before = desk.standing()
    window = desktop_window(wid=under, w=401, h=301)
    window.start_video(fps=10)
    time.sleep(1.5)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(window.stop_video())
    assert desk.standing() == before
    shown = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    one = 402 * 302 * 3
    assert 12 <= len(shown) / one <= 25, "as long as what it shows"
    for name, spot, colour in (("ground", (20, 20), RED), ("square", (150, 150), GREEN)):
        at = (spot[1] * 402 + spot[0]) * 3
        assert all(abs(got - asked) < 12 for got, asked in zip(shown[at:at + 3], colour, strict=True)), name


def test_a_window_showing_nothing_says_so_and_stays_down(desk: Desktop) -> None:
    under = desk.window(120, 100, 400, 300, RED, GREEN)
    desk.window(60, 50, 700, 600, BLUE, BLUE)
    desk.minimise(under)
    before = desk.standing()
    with pytest.raises(CaptureError, match="minimised or on another workspace.*launch_app"):
        desktop_window(wid=under).capture()
    with pytest.raises(CaptureError, match="minimised"):
        desktop_window(wid=under).start_video()
    assert desk.standing() == before


def test_a_closed_window_is_named_as_such(desk: Desktop) -> None:
    under = desk.window(120, 100, 400, 300, RED, GREEN)
    desk.close(under)
    with pytest.raises(CaptureError, match="Could not capture"):
        desktop_window(wid=under).capture()


def test_a_recording_ends_with_its_window(desk: Desktop) -> None:
    under = desk.window(120, 100, 400, 300, RED, GREEN)
    window = desktop_window(wid=under)
    window.start_video(fps=10)
    time.sleep(0.5)
    desk.close(under)
    time.sleep(0.3)
    assert len(window.stop_video()) > 500
