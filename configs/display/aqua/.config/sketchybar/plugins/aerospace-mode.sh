#!/usr/bin/env bash
# The AeroSpace binding mode as waybar's submap pill, hidden while the mode is main.
mode=$(aerospace list-modes --current)
if [[ -z "$mode" || "$mode" == main ]]; then
  sketchybar --set "$NAME" drawing=off
else
  sketchybar --set "$NAME" drawing=on label="  $mode"
fi
