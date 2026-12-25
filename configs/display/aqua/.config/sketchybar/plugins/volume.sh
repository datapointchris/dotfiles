#!/usr/bin/env bash
# waybar's pulseaudio pill: the output volume and the output's name. A click opens the
# outputs as a popup, as rofi-audio lists the sinks, and picking one switches to it.
source "${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar/theme-and-font.sh"

case "$SENDER" in
  mouse.clicked)
    if [[ "$(sketchybar --query "$NAME" | jq -r '.popup.drawing')" == on ]]; then
      sketchybar --set "$NAME" popup.drawing=off
      exit 0
    fi
    menu=(--remove "/$NAME\.output\..*/")
    index=0
    current=$(SwitchAudioSource -c -t output)
    while IFS= read -r output; do
      color="$FG"
      [[ "$output" == "$current" ]] && color="$BLUE"
      menu+=(--add item "$NAME.output.$index" "popup.$NAME"
        --set "$NAME.output.$index" label="$output" label.color="$color" background.drawing=off
        click_script="SwitchAudioSource -t output -s $(printf '%q' "$output"); sketchybar --set $NAME popup.drawing=off --trigger volume_change")
      index=$((index + 1))
    done < <(SwitchAudioSource -a -t output)
    sketchybar "${menu[@]}" --set "$NAME" popup.drawing=on
    exit 0
    ;;
  mouse.exited.global)
    sketchybar --set "$NAME" popup.drawing=off
    exit 0
    ;;
esac

settings=$(osascript -e 'get volume settings')
volume="${INFO:-$(sed -E 's/.*output volume:([0-9]+).*/\1/' <<<"$settings")}"
output=$(SwitchAudioSource -c -t output)

# waybar's format-icons are empty strings on the Arch desk, so each format opens on a space.
if [[ "$settings" == *"output muted:true"* ]]; then
  sketchybar --set "$NAME" label=" Muted" label.color="$FG_DARK"
else
  sketchybar --set "$NAME" label=" ${volume}% · ${output}" label.color="$YELLOW"
fi
