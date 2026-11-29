"""Base's waybar pill and Hyprland key each run a panel script, which only an overlay deploys.

The script and its behavior are tested where they live. This pins the two callers
here to the one path, so renaming either side breaks a test rather than a desk.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

WAYLAND = Path(__file__).resolve().parents[2] / 'configs' / 'display' / 'wayland' / '.config'
PANEL_WINDOW = '~/.config/waybar/doit-panel-window.sh'


def toggle_command(caller: str) -> str:
    if caller == 'pill':
        return json.loads((WAYLAND / 'waybar' / 'config.jsonc').read_text())['custom/doit-desk-nudge']['on-click']
    bind = re.search(r"exec_cmd\('([^']*doit-panel-window[^']*)'\)", (WAYLAND / 'hypr' / 'conf' / 'keybindings.lua').read_text())
    assert bind is not None, 'no Hyprland bind runs the panel script'
    return bind.group(1)


@pytest.mark.parametrize('caller', ['pill', 'key'])
def test_the_pill_and_the_key_run_the_path_the_overlay_deploys(caller: str) -> None:
    assert toggle_command(caller) == PANEL_WINDOW
