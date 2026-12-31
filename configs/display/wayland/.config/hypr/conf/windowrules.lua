-- Window rules
-- See https://wiki.hypr.land/Configuring/Basics/Window-Rules/

hl.window_rule({
  name = 'float-dialogs',
  match = { title = '^(Open|Open File|Save As|Choose Files|Confirm|File Operation Progress)$' },
  float = true,
})

-- Float and center pavucontrol (audio settings)
hl.window_rule({
  name = 'pavucontrol',
  match = { class = '^(pavucontrol)$' },
  float = true,
  center = true,
})

-- Firefox Picture-in-Picture
hl.window_rule({
  name = 'picture-in-picture',
  match = { title = '^(Picture-in-Picture)$' },
  float = true,
  pin = true,
  keep_aspect_ratio = true,
})

hl.window_rule({
  name = 'browser-sharing-indicator',
  match = { title = '(Sharing Indicator)$' },
  float = true,
  no_focus = true,
})

-- Prevent screen from turning off during fullscreen video
hl.window_rule({
  name = 'idle-inhibit-fullscreen-video',
  match = { class = '^(vivaldi|firefox|mpv)$' },
  idle_inhibit = 'fullscreen',
})

-- Ghostty theme preview windows (float like on macOS)
hl.window_rule({
  name = 'ghostty-theme-preview',
  match = { class = '^(com.mitchellh.ghostty)$', title = '^(THEME PREVIEW:)(.*)$' },
  float = true,
})

hl.window_rule({
  name = 'polkit-dialog',
  match = { class = '^(org.kde.polkit-kde-authentication-agent-1)$' },
  float = true,
  center = true,
})

-- The capture window that SUPER+C and the capture pill open, raised off the desktop:
-- a wide border running light to dark reads as a bevel. A rule cannot size a
-- window's shadow, so dimming what is behind it carries the depth.
hl.window_rule({
  name = 'ingestion-capture-window',
  match = { class = '^(ingestion\\.capture)$' },
  float = true,
  center = true,
  size = 'monitor_w*0.33 monitor_h*0.33',
  border_size = 6,
  border_color = { colors = { 'rgba(ffffffcc)', 'rgba(000000cc)' }, angle = 45 },
  dim_around = true,
})

-- The dictionary page that `dict <word>` opens from the rofi launcher.
hl.window_rule({
  name = 'dict-lookup',
  match = { class = '^(dict\\.lookup)$' },
  float = true,
  center = true,
  size = 'monitor_w*0.45 monitor_h*0.7',
})

-- doit's panel, which the desk nudge pill and SUPER+N open, raised the same way as the capture window.
-- Nine tenths of the height holds the whole panel at half the width, so it opens without a scrollbar.
hl.window_rule({
  name = 'doit-panel-window',
  match = { title = '^(doit panel)$' },
  float = true,
  center = true,
  size = 'monitor_w*0.5 monitor_h*0.9',
  border_size = 6,
  border_color = { colors = { 'rgba(ffffffcc)', 'rgba(000000cc)' }, angle = 45 },
  dim_around = true,
})

-- The forecast page that a click on the weather pill opens.
hl.window_rule({
  name = 'weatherboard',
  match = { title = '^(weatherboard)$' },
  float = true,
  center = true,
  size = 'monitor_w*0.42 monitor_h*0.68',
})

-- The calendar page that a click on the clock pill opens.
hl.window_rule({
  name = 'calendarboard',
  match = { title = '^(calendarboard)$' },
  float = true,
  center = true,
  size = 'monitor_w*0.45 monitor_h*0.62',
})

-- Rofi already floats; this keeps keyboard focus on it
hl.window_rule({
  name = 'rofi',
  match = { class = '^(Rofi)$' },
  stay_focused = true,
})
