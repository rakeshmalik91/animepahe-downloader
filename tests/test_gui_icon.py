"""The app icon must never reach a label at its native 1024x1024 size.

Regression: in frozen release builds Pillow was not installed (it was only
present on the dev machine via unrelated packages), so the splash's PIL
resize failed and the ``tk.PhotoImage`` fallback showed the full-size icon
cropped inside the 480x270 splash window, pushing the title and status
text off-screen.
"""

import os
import sys
from unittest.mock import patch

import pytest
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gui

ICON_PNG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "media",
    "app_icon.png",
)


@pytest.fixture
def tk_root():
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
    except Exception:
        root = None
    yield root
    if root:
        try:
            root.destroy()
        except Exception:
            pass


def test_icon_loader_scales_to_target_size(tk_root):
    if tk_root is None:
        pytest.skip("no Tk display available")
    photo = gui._load_scaled_photo(ICON_PNG, 72)
    assert photo.width() == 72
    assert photo.height() == 72


def test_icon_loader_without_pillow_still_scales(tk_root):
    """The release-build scenario: PIL import fails, Tk subsample must cap the size."""
    if tk_root is None:
        pytest.skip("no Tk display available")
    blocked = {"PIL": None, "PIL.Image": None, "PIL.ImageTk": None}
    with patch.dict(sys.modules, blocked):
        photo = gui._load_scaled_photo(ICON_PNG, 72)
    assert 0 < photo.width() <= 72
    assert 0 < photo.height() <= 72
