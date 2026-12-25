#!/usr/bin/env bash
# waybar's cpu, memory and temperature, from one macmon sample. Apple silicon exposes no
# public temperature sensor, and macmon reads the SoC's without sudo.
source "${XDG_CONFIG_HOME:-$HOME/.config}/sketchybar/theme-and-font.sh"

sample=$(macmon pipe --samples 1 --interval 200 2>/dev/null) || exit 0

# Gigabytes to one decimal, as waybar's {used:0.1f} prints them, 24 as 24.0
read -r cpu used total celsius < <(jq -r '
  def gigabytes: . / 1073741824 * 10 | round / 10 | tostring | if test("[.]") then . else . + ".0" end;
  [(.cpu_active_ratio * 100 | round), (.memory.ram_usage | gigabytes),
   (.memory.ram_total | gigabytes), (.temp.cpu_temp_avg | round)] | @tsv' <<<"$sample")

# waybar's critical-threshold
if ((celsius >= 85)); then
  temperature=(label="${celsius}°C HOT" label.color="$RED")
else
  temperature=(label="${celsius}°C" label.color="$ORANGE")
fi

sketchybar --set cpu label="CPU ${cpu}%" \
  --set memory label="RAM ${used}/${total} GB" \
  --set temperature "${temperature[@]}"
