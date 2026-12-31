# machine-cleanup

`machine-cleanup --help` says how the policy files combine, what each kind of cleaner reads, and
what a run spares. This page holds why it is built that way.

## One engine reads one policy, because separate cleaners never read the disk

Before this engine, a desk's caches were held by separate scripts, each with its own config,
thresholds and install path: a Go build trim, a Go module trim, a root Docker prune, and an
overlay's trim of the build caches. None read how full the disk was. On 2026-12-30 a 158 GB desk sat
under its 25 GiB work floor for hours. The overlay's trim had landed hours earlier, and no desk had
installed its timer yet. Clearing the caches by hand that day took that desk from 123 GB used to
59 GB.

The engine follows two patterns:

- **Declarative cleanup rules**, as systemd-tmpfiles and logrotate do. Each cache is a few lines of
  policy, and one engine enforces every one. One file shows every cache a machine holds and its
  cap.
- **Garbage collection with watermarks**, as the kubelet's image garbage collector does. Under a
  low-free mark, the run clears past the caps, cheapest to rebuild first, until free reaches a stop
  mark. The gap between the marks keeps it from clearing a little every hour.

The kubelet's marks are shares of the disk. These marks are absolute sizes. A 160 GB guest and a
2 TB desk need the same free space for one build.

Marks apply per filesystem. On some machines, `/home`, `/var/tmp` and Docker's root sit on
different disks. Clearing one of them frees nothing on another. So each cleaner counts against the
filesystem that holds its own path.

## The engine and its base policy name nothing private, and an overlay adds the rest

The engine is a universal app in base dotfiles, because cleaning Go, uv, pre-commit and Docker caches
needs nothing private. Base's `policy.toml` declares those. An overlay adds its own caches and its
per-host sizes in `policy.d/`. Each fragment merges over base key by key. No coordinate axis says
how big a disk is. So when one machine's disk differs from the rest, the overlay gives it a
`[host.<name>]` table.

Docker cleans as this account, from the same user timer. Root's unit reached a box only where its
system half was applied. A guest desk never had that half applied.

## uv's cache waits for every uv process that holds its lock

uv holds a shared lock on its cache for as long as a `uv run` lasts, and `uv cache prune` and
`clean` wait for it. The engine runs under `uv run --no-cache`, so it never holds that lock itself.
It checks the lock without waiting, and leaves uv alone while a uv process holds it.

On a desk where scripts run for days under `uv run --script`, the lock is never free. On
2026-12-31 one desk's uv cache held 40 GiB, with nine such processes holding its lock. One had run
for three days. Of the archive's 35 GiB, 14.3 GiB was held only by the cache, counted with
`find -links 1`. The rest was hard-linked into virtual environments as well, so removing it from the
cache frees nothing until those environments go.

## The module cache cap leaves third-party modules what the user's own recent versions leave

The cap takes the oldest module downloads first, and a download is not a use. When the cap takes a
version that a build still uses, that build downloads it again, once. On 2026-12-31 one desk's
module cache held 46.8 GiB over 4,099 versions, counted by their `.mod` files. 17.6 GiB of that was
the user's own modules, one pseudo-version per commit. The private-age pass takes those after two
weeks, and no sooner.

That day's first run at 20 GiB took 3,199 versions, 26.9 GiB, and kept 900. Of the 21.9 GB it
kept, the user's own versions from those two weeks held 14.7 GB. Third-party modules had the other
7 GB. A dry run at 8 GiB planned to keep about a hundred versions.
