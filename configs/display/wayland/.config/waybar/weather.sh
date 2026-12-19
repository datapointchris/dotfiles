#!/usr/bin/env bash
# The weather pill: Open-Meteo's reading at this machine's location, as waybar's JSON.
# ~/.config/waybar/weather.env, never committed, sets two lines:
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
[[ -n ${WEATHER_LATITUDE:-} && -n ${WEATHER_LONGITUDE:-} ]] || exit 0

# The provider adapter: the only code that knows Open-Meteo's request and schema.
read_provider() {
  local url="https://api.open-meteo.com/v1/forecast?latitude=${WEATHER_LATITUDE}&longitude=${WEATHER_LONGITUDE}"
  url+="&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day"
  url+="&hourly=temperature_2m,precipitation_probability,weather_code&forecast_hours=12"
  url+="&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days=3"
  url+="&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=auto&timeformat=unixtime"
  curl --fail --silent --show-error --max-time 15 "$url" \
    | jq -ce '
        # Open-Meteo documents each WMO weather code. Each maps to a summary and an icon name.
        def wmo: {
          "0": ["Clear sky", "clear"], "1": ["Mainly clear", "clear"],
          "2": ["Partly cloudy", "partly-cloudy"], "3": ["Overcast", "cloudy"],
          "45": ["Fog", "fog"], "48": ["Freezing fog", "fog"],
          "51": ["Light drizzle", "rain"], "53": ["Moderate drizzle", "rain"], "55": ["Dense drizzle", "rain"],
          "56": ["Light freezing drizzle", "sleet"], "57": ["Dense freezing drizzle", "sleet"],
          "61": ["Slight rain", "rain"], "63": ["Moderate rain", "rain"], "65": ["Heavy rain", "rain"],
          "66": ["Light freezing rain", "sleet"], "67": ["Heavy freezing rain", "sleet"],
          "71": ["Slight snowfall", "snow"], "73": ["Moderate snowfall", "snow"], "75": ["Heavy snowfall", "snow"],
          "77": ["Snow grains", "snow"],
          "80": ["Slight rain showers", "rain"], "81": ["Moderate rain showers", "rain"],
          "82": ["Violent rain showers", "rain"],
          "85": ["Slight snow showers", "snow"], "86": ["Heavy snow showers", "snow"],
          "95": ["Thunderstorm", "thunderstorm"], "96": ["Thunderstorm with slight hail", "thunderstorm"],
          "97": ["Heavy thunderstorm", "thunderstorm"], "99": ["Thunderstorm with heavy hail", "thunderstorm"]
        }[tostring] // ["Unknown", "none"];
        def daypart(is_day): if . == "clear" or . == "partly-cloudy" then "\(.)-\(if is_day == 1 then "day" else "night" end)" else . end;
        def chance: (. // 0) / 100;
        .current as $c | .hourly as $h | .daily as $d
        | {
            fetched: (now | floor),
            offset: .utc_offset_seconds,
            credit: "Weather data by Open-Meteo.com",
            icon: ($c.weather_code | wmo[1] | daypart($c.is_day)),
            summary: ($c.weather_code | wmo[0]),
            temperature: $c.temperature_2m,
            feels_like: $c.apparent_temperature,
            wind: $c.wind_speed_10m,
            hours: [range($h.time | length) as $i | {
              time: $h.time[$i], summary: ($h.weather_code[$i] | wmo[0]),
              temperature: $h.temperature_2m[$i], precip: ($h.precipitation_probability[$i] | chance)
            }],
            days: [range($d.time | length) as $i | {
              time: $d.time[$i], summary: ($d.weather_code[$i] | wmo[0]),
              high: $d.temperature_2m_max[$i], low: $d.temperature_2m_min[$i],
              precip: ($d.precipitation_probability_max[$i] | chance)
            }]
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
    | (["Hour", "Temp", "Precip", "Sky"],
       (.hours[] | [(.time | at("%-I %p"; $r.offset)), (.temperature | degrees), (.precip | percent), .summary]))
    | @tsv' <<<"$reading" | column -t -s $'\t'
  echo
  jq -r "$definitions"'
    . as $r
    | (["Day", "High", "Low", "Precip", "Summary"],
       (.days[] | [(.time | at("%a %-d"; $r.offset)), (.high | degrees), (.low | degrees), (.precip | percent), .summary]))
    | @tsv' <<<"$reading" | column -t -s $'\t'
  echo
  jq -r '.credit' <<<"$reading"
  exit 0
fi

jq -c --argjson stale "$stale" "$definitions"'
  . as $r
  | {
      text: "\(.icon | glyph) \(.temperature | degrees)",
      class: ([.icon | condition] + if $stale then ["stale"] else [] end),
      tooltip: ([
        headline,
        "Precip, next 6h: \([.hours[:6][] | .precip | percent] | join("  "))",
        "",
        (.days[:2] | to_entries[] | "\(["Today", "Tomorrow"][.key]): \(.value.high | degrees) / \(.value.low | degrees), \(.value.summary)")
      ] + (if $stale then ["", last_reading] else [] end) + ["", .credit]
      | map(@html) | join("\n"))
    }' <<<"$reading"
exit 0
