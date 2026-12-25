#!/usr/bin/env bash
# The default route's address, as waybar's format-ethernet prints it. macOS redacts a
# Wi-Fi network's name from any process that holds no Location permission, so Wi-Fi
# prints its address too.
source "${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar/theme-and-font.sh"

interface=$(route -n get default 2>/dev/null | awk '/interface:/ { print $2 }')
address=$([[ -n "$interface" ]] && ipconfig getifaddr "$interface" 2>/dev/null)

if [[ -n "$address" ]]; then
  sketchybar --set "$NAME" label="$address " label.color="$MAGENTA"
else
  sketchybar --set "$NAME" label="Disconnected " label.color="$RED"
fi
