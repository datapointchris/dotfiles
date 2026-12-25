#!/usr/bin/env bash
# The colors and font every item draws in, sourced by sketchybarrc and by each plugin.
#
# `theme` writes themes/current.sh and `font` writes fonts/current.sh, each beside this
# file. Neither is declared in this repo, because both tools write with `cat >`, which
# would follow a deployed symlink into the checkout. Until each has run, the values here
# stand in for them.

sketchybar_home="${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar"

export BG=0xff1d1f21 BG_HIGHLIGHT=0xff363a40 BORDER=0xff373b41
export FG=0xffc5c8c6 FG_DARK=0xffa3a4a3
export RED=0xffff7c7d GREEN=0xff9ec400 YELLOW=0xffffc400 BLUE=0xff4eb6fe
export MAGENTA=0xffc397d8 CYAN=0xff70c0b1 ORANGE=0xfff79802
[[ -f "$sketchybar_home/themes/current.sh" ]] && source "$sketchybar_home/themes/current.sh"

export FONT_FAMILY="Roboto Mono Nerd Font" FONT_DIGIT_SCALE=1
[[ -f "$sketchybar_home/fonts/current.sh" ]] && source "$sketchybar_home/fonts/current.sh"

# waybar's 10.75pt at the 96 dpi `font` calibrates from is 14.33px, and a point is a
# pixel on a display at 1x.
FONT="$FONT_FAMILY:Regular:$(awk -v scale="$FONT_DIGIT_SCALE" 'BEGIN { printf "%.1f", 14.33 * scale }')"
export FONT
