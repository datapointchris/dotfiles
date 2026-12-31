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

So uv's cap does not hold on such a desk. The engine never passes `--force`, because a forced clean
removes the environments that running scripts still import from.

*Rejected:* moving the long-lived scripts off the lock, by `--no-cache` where a script declares no
dependencies and an installed uv tool where it does. That work spans three repos. The space it
would free does not repay it.

## The module cap takes the version read longest ago, because a download is not a use

Go never rewrites a module's files once it extracts them. So the `.mod` file's mtime records only
the download. When a repo pins a version for a year, that version is the oldest download in the
cache. Every build still reads it. When a cleaner removes a tree that a running build has already
listed, that build fails with `no such file or directory` as it compiles. Only the next build
downloads the version again.

On 2026-12-31 one desk's module cache held 46.8 GiB over 4,099 versions, counted by their `.mod`
files. The first run at a 20 GiB cap ordered them by download, and took 3,199. One of them,
`golang.org/x/sys` v0.50.0, was extracted again 15 minutes later.

Go's loader reads the header of every `.go` file in each package a build uses, even when the build
cache holds every result. That read moves the file's atime. Under `relatime`, the Linux default,
an atime moves at most once a day. So the cleaner orders each version by the newest atime among
its tree's files. With `spare_newer = "2d"`, it keeps every version that a build read in the last
day. Of the 317 versions kept that day with downloads over three days old, 49 had a file read in the
last two days. Download order would have taken those first. A directory's atime never counts,
because the cleaner's own walk lists every directory.

Where a mount records no reads, as under `noatime`, each atime stays at its extraction. The order
then falls back to the download.

*Rejected:* skipping the module cap while any Go process runs. Editors keep gopls running all day
and sessions build all day, so the cap would rarely run on a busy desk.
