# Removing iwd Renames wlan0 at the Next Boot

## Problem

After a reboot, Wi-Fi stayed disconnected. Picking the network asked for the password again. The
saved NetworkManager profile still existed with its password. The log held no activation attempt and
no error. It showed only the rename:

```text
device (wlan0): interface index 3 renamed iface from 'wlan0' to 'wlp6s0'
```

The profile carried `connection.interface-name: wlan0`, so it matched no device.

Someone had run `pacman -Rs iwd` during the boot before. The `iwd` package ships
`/usr/lib/systemd/network/80-iwd.link`. That file keeps the kernel's name for a wireless card.
Without it, udev applies the predictable name. The rename waits for a reboot, so nothing breaks when
the package is removed.

## Solution

Keep `iwd` removed if NetworkManager runs on `wpa_supplicant`. The predictable name is the udev
default. Clear the interface binding on the original profile. It keeps its name and password:

```bash
nmcli connection modify <profile> connection.interface-name ""
nmcli connection up <profile>
```

If entering the password again already made a copy such as `<profile> 1`, delete the copy once the
original connects:

```bash
nmcli connection delete "<profile> 1"
```

## Key Learnings

- NetworkManager silently skips any profile bound to a missing interface. Compare the profile's
  `interface-name` against `nmcli device status`.
- Removing a package that ships a `.link` file can rename an interface at the next boot. List them
  with `pacman -Ql <package> | grep '\.link$'` before removing it.
