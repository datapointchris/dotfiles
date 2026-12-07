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

Clear the interface binding on the saved profile. The profile keeps its password:

```bash
nmcli connection modify <profile> connection.interface-name ""
```

If entering the password again already made a second profile, delete the stale one instead:

```bash
nmcli -f NAME,UUID,TYPE connection show
nmcli -f connection.interface-name connection show <profile>
nmcli connection delete <profile>
```

## Key Learnings

- NetworkManager silently skips any profile bound to a missing interface. Compare the profile's
  `interface-name` against `nmcli device status`.
- Removing a package that ships a `.link` file can rename an interface at the next boot. List them
  with `pacman -Ql <package> | grep '\.link$'` before removing it.
