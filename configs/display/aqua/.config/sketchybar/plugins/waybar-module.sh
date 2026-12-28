#!/usr/bin/env bash
# Draws a waybar custom module as one pill, so a script written for waybar runs on both
# desks unchanged. Usage, as an item's script: waybar-module.sh <command> [args...]
#
# The command prints {"text", "class", "tooltip"}. Printing nothing, or failing, hides
# the pill, as waybar hides the module. The class colors the text as style.css does, and
# the tooltip shows under the pill while the pointer is on it.
source "${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar/theme-and-font.sh"

state="${XDG_CACHE_HOME:-$HOME/.cache}/sketchybar"
mkdir -p "$state"

show_tooltip() {
  [[ -s "$state/$NAME.tooltip" ]] || return 0
  local lines=(--remove "/$NAME\.tooltip\..*/") line index=0
  while IFS= read -r line; do
    lines+=(--add item "$NAME.tooltip.$index" "popup.$NAME"
      --set "$NAME.tooltip.$index" label="$line" background.drawing=off
      label.padding_left=8 label.padding_right=8)
    index=$((index + 1))
  done <"$state/$NAME.tooltip"
  sketchybar "${lines[@]}" --set "$NAME" popup.drawing=on
}

# waybar's flash on a ready desk nudge: the pill and its text trade colors until the
# class moves off ready, for at most one update's interval.
flash() {
  mkdir "$state/$NAME.flashing" 2>/dev/null || return 0
  local _
  for _ in 1 2 3 4 5 6 7 8 9; do
    [[ "$(cat "$state/$NAME.class")" == ready ]] || break
    sketchybar --animate sin 24 --set "$NAME" background.color="$YELLOW" label.color="$BG"
    sleep 0.8
    sketchybar --animate sin 24 --set "$NAME" background.color="$BG_HIGHLIGHT" label.color="$YELLOW"
    sleep 0.8
  done
  rmdir "$state/$NAME.flashing"
}

case "$SENDER" in
  mouse.entered)
    show_tooltip
    exit 0
    ;;
  mouse.exited | mouse.exited.global)
    sketchybar --set "$NAME" popup.drawing=off
    exit 0
    ;;
esac

json=$("$@" 2>/dev/null) || json=""
if [[ -z "$json" ]] || ! jq -e 'type == "object"' >/dev/null 2>&1 <<<"$json"; then
  sketchybar --set "$NAME" drawing=off
  exit 0
fi

text=$(jq -r '.text // ""' <<<"$json")
class=$(jq -r '.class | if type == "array" then (.[0] // "") else (. // "") end' <<<"$json")
printf '%s\n' "$class" >"$state/$NAME.class"
# The tooltip is Pango markup, and a label takes plain text.
jq -r '.tooltip // ""' <<<"$json" \
  | sed -E 's/<[^>]*>//g; s/&lt;/</g; s/&gt;/>/g; s/&quot;/"/g; s/&#39;/'"'"'/g; s/&amp;/\&/g' \
    >"$state/$NAME.tooltip"

# style.css's color for each class any module prints, and fg for the rest
case "$class" in
  none | paused | no_desk | stopped | stale | unreached) color="$FG_DARK" ;;
  default | firing | clear | ready | silent | holding) color="$YELLOW" ;;
  high | storm | recording | held | refused | failed) color="$RED" ;;
  rain) color="$CYAN" ;;
  saved) color="$GREEN" ;;
  *) color="$FG" ;;
esac

sketchybar --set "$NAME" drawing=on label="$text" label.color="$color" background.color="$BG_HIGHLIGHT"
# Detached from the script's output, which SketchyBar reads until it closes.
if [[ "$class" == ready ]]; then
  flash </dev/null >/dev/null 2>&1 &
  disown
fi
exit 0
