#!/usr/bin/env bash
# waybar's clock format: 09:41 PM · 2026-12-24
sketchybar --set "$NAME" label="$(date '+%I:%M %p · %Y-%m-%d')"
