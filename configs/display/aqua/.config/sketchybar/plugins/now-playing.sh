#!/usr/bin/env bash
# waybar's mpris pill: ♪ title - artist, [paused] while paused, hidden while stopped.
#
# ypl answers first, because it names the track inside a mix rather than the video.
# media-control reads what macOS shows as Now Playing for every other player. macOS 15.4
# closed that to unentitled programs, and media-control reaches it through /usr/bin/perl,
# which keeps the entitlement.

if now=$(ypl now --json 2>/dev/null); then
  label=$(jq -r 'if .track then "\(.track.title) - \(.track.artist // .channel_title)"
    else "\(.title) - \(.channel_title)" end' <<<"$now")
  sketchybar --set "$NAME" drawing=on label="♪ $label"
  exit 0
fi

now=$(media-control get 2>/dev/null)
if [[ -z "$now" || "$now" == null ]]; then
  sketchybar --set "$NAME" drawing=off
  exit 0
fi

label=$(jq -r '"\(.title // "") - \(.artist // "")" + (if .playing then "" else " [paused]" end)' <<<"$now")
sketchybar --set "$NAME" drawing=on label="♪ $label"
