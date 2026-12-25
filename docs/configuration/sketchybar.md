# SketchyBar

The Mac's top bar is the Arch desk's waybar redrawn in SketchyBar: the same modules in the same
order, the same pill sizes and spacing, and the same colors from `theme`. Every reading sits in the
same place on both desks. `configs/display/aqua/.config/sketchybar/sketchybarrc`
maps each waybar module to its item.

## SketchyBar replaces the menu bar rather than sitting under it

`NSGlobalDomain _HIHideMenuBar` hides the macOS menu bar, and SketchyBar takes its strip. Two bars
stacked would cost the screen 70pt and still not look like the Arch desk. The menu bar slides down
over SketchyBar when the pointer touches the top edge, which is how its app menus and status items
stay reachable. A running app reads the key at launch, so the menu bar leaves fully at the next
login. System Events' `autohide menu bar` hides it for every running app at once.

*Rejected:* Übersicht and the simple-bar widget on it. Both draw on the desktop layer, behind
windows, so neither behaves as a bar above them.

## AeroSpace starts it and drives its workspace pills

`after-startup-command` starts SketchyBar beside JankyBorders, as Hyprland's autostart starts
waybar. It starts through `zsh -c`, because the plugins inherit SketchyBar's environment and only
`.zshenv` puts `~/.local/bin` and `~/go/bin` on that PATH. `exec-on-workspace-change` and
`on-mode-changed` send the two events that repaint the workspace pills and the mode pill.
`persistent-workspaces` keeps an empty workspace's pill, as Hyprland's persistent rules keep it in
waybar.

SketchyBar reserves no screen space the way a layer-shell bar does. So `gaps.outer.top` in
`aerospace.toml` holds the bar's 40pt height plus Hyprland's 5px outer gap.

## The plugins are found through the deployed directory

SketchyBar sets `CONFIG_DIR` to the resolved directory of `sketchybarrc`. Under a generation, that
directory is base's tree. It holds none of an overlay's files. An overlay's plugin only meets
base's plugins under `~/.config/sketchybar/plugins`, so `sketchybarrc` and every plugin
reach each other through that path. waybar's config names `~/.config/waybar/` the same way.

## A waybar module's script runs unchanged

`plugins/waybar-module.sh` runs any script that prints waybar's custom-module JSON and draws its
`text`, `class` and `tooltip` as one pill. The weather and the overlay's modules use it with the
scripts waybar runs. SketchyBar draws each label in one color. When a module's text mixes colors,
its plugin draws one item per colored run, inside a bracket that draws the pill.

SketchyBar measures a label by its ink, so a space at either end of one draws nothing.
`sketchybarrc` measures one space's advance in the current font at startup, as the width of two
spaces less one, and writes it to `~/.cache/sketchybar/space-advance`. When a plugin draws colored
runs, it turns their edge spaces into padding of that width.

## Some waybar modules have no macOS source

| waybar module | On the Mac |
| --- | --- |
| `tray` | None. macOS keeps status items in the hidden menu bar, with no tray API for another bar to read. |
| `privacy` | None. macOS draws its camera and microphone dot in the hidden menu bar, and publishes no screen-sharing state. |
| `network`'s Wi-Fi name | The address instead. macOS redacts the network's name from any process without Location permission. |
| `mpris` | `ypl now` for ypl's mixes, then `media-control`. macOS 15.4 closed Now Playing to unentitled programs. `/usr/bin/perl` keeps the entitlement, and `media-control` reads Now Playing through it. |
| `temperature`, `cpu`, `memory` | One `macmon` sample. Apple silicon exposes no public temperature sensor, and macmon reads the SoC's without sudo. |
