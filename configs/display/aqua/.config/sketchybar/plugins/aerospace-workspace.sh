#!/usr/bin/env bash
# One workspace pill: waybar's active button where AeroSpace focuses this workspace, and
# its hover color under the pointer. AeroSpace's trigger names the focused workspace, and
# every other event asks AeroSpace.
source "${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar/theme-and-font.sh"

if [[ "$SENDER" == mouse.entered ]]; then
  sketchybar --set "$NAME" background.color="$BG_HIGHLIGHT"
  exit 0
fi

focused="${FOCUSED_WORKSPACE:-$(aerospace list-workspaces --focused)}"
if [[ "${NAME#workspace.}" == "$focused" ]]; then
  sketchybar --set "$NAME" background.color="$BG_HIGHLIGHT" label.color="$BLUE"
else
  sketchybar --set "$NAME" background.color=0x00000000 label.color="$FG_DARK"
fi
