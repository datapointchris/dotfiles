#!/usr/bin/env bash
# The weather pill: Pirate Weather's reading at this machine's location, as waybar's JSON.
# ~/.config/waybar/weather.env, mode 600 and never committed, sets three lines:
#   PIRATE_WEATHER_API_KEY=<key from pirateweather.net>
#   WEATHER_LATITUDE=<decimal degrees, north positive>
#   WEATHER_LONGITUDE=<decimal degrees, east positive>
# Without them it prints nothing, so waybar hides the pill. `--forecast` prints the click's table.
set -uo pipefail

env_file="${XDG_CONFIG_HOME:-$HOME/.config}/waybar/weather.env"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/waybar-weather.json"
reuse_seconds=600
stale_seconds=$((3 * 3600))

[[ -r $env_file ]] || exit 0
# shellcheck source=/dev/null
source "$env_file"
[[ -n ${PIRATE_WEATHER_API_KEY:-} && -n ${WEATHER_LATITUDE:-} && -n ${WEATHER_LONGITUDE:-} ]] || exit 0

# The provider adapter: the only code that knows Pirate Weather's request and schema.
read_provider() {
  local url="https://api.pirateweather.net/forecast/header/${WEATHER_LATITUDE},${WEATHER_LONGITUDE}?units=us&exclude=minutely,alerts"
  # curl reads the key's header from stdin, so no process listing shows it.
  printf 'header = "apikey: %s"\n' "$PIRATE_WEATHER_API_KEY" \
    | curl --fail --silent --show-error --max-time 15 --config - "$url" \
    | jq -ce '
        {
          fetched: (now | floor),
          offset: (.offset * 3600),
          icon: .currently.icon,
          summary: .currently.summary,
          temperature: .currently.temperature,
          feels_like: .currently.apparentTemperature,
          wind: .currently.windSpeed,
          hours: [.hourly.data[:12][] | {time, summary, temperature, rain: .precipProbability}],
          days: [.daily.data[:3][] | {time, summary, high: .temperatureHigh, low: .temperatureLow, rain: .precipProbability}]
        }
        | select(.temperature != null)'
}

cache_age=$(($(date +%s) - $(stat -c %Y "$cache" 2>/dev/null || echo 0)))
stale=false
if ((cache_age < reuse_seconds)); then
  reading=$(<"$cache")
elif reading=$(read_provider); then
  mkdir -p "${cache%/*}"
  printf '%s\n' "$reading" >"$cache.$$" && mv "$cache.$$" "$cache"
elif ((cache_age < stale_seconds)); then
  reading=$(<"$cache")
  stale=true
else
  exit 0
fi

definitions='
  def glyph: {
    "clear-day": "\ue30d", "clear-night": "\ue32b",
    "partly-cloudy-day": "\ue302", "partly-cloudy-night": "\ue37e",
    "cloudy": "\ue312", "fog": "\ue313", "wind": "\ue34b",
    "rain": "\ue318", "snow": "\ue31a", "sleet": "\ue3ad", "hail": "\ue314",
    "thunderstorm": "\ue31d"
  }[.] // "\ue374";
  def condition: {
    "clear-day": "clear", "clear-night": "clear",
    "rain": "rain", "snow": "snow", "sleet": "snow", "hail": "snow",
    "thunderstorm": "storm"
  }[.] // "cloud";
  def degrees: "\(round)°";
  def percent: "\(. * 100 | round)%";
  def at(format; offset): . + offset | strftime(format);
  def headline: "\(.summary), \(.temperature | degrees), feels like \(.feels_like | degrees), wind \(.wind | round) mph";
  def last_reading: "Last reading \(.fetched | strflocaltime("%-I:%M %p"))";
'

if [[ ${1:-} == --forecast ]]; then
  jq -r --argjson stale "$stale" "$definitions"'headline, (select($stale) | last_reading)' <<<"$reading"
  echo
  jq -r "$definitions"'
    . as $r
    | (["Hour", "Temp", "Rain", "Sky"],
       (.hours[] | [(.time | at("%-I %p"; $r.offset)), (.temperature | degrees), (.rain | percent), .summary]))
    | @tsv' <<<"$reading" | column -t -s $'\t'
  echo
  jq -r "$definitions"'
    . as $r
    | (["Day", "High", "Low", "Rain", "Summary"],
       (.days[] | [(.time | at("%a %-d"; $r.offset)), (.high | degrees), (.low | degrees), (.rain | percent), .summary]))
    | @tsv' <<<"$reading" | column -t -s $'\t'
  exit 0
fi

jq -c --argjson stale "$stale" "$definitions"'
  . as $r
  | {
      text: "\(.icon | glyph) \(.temperature | degrees)",
      class: ([.icon | condition] + if $stale then ["stale"] else [] end),
      tooltip: ([
        headline,
        "Rain, next 6h: \([.hours[:6][] | .rain | percent] | join("  "))",
        "",
        (.days[:2] | to_entries[] | "\(["Today", "Tomorrow"][.key]): \(.value.high | degrees) / \(.value.low | degrees), \(.value.summary)")
      ] + if $stale then ["", last_reading] else [] end
      | map(@html) | join("\n"))
    }' <<<"$reading"
exit 0
