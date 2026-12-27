# Docker Configuration

Each platform reaches Docker by a different route, and the differences are architectural rather
than cosmetic. This page records the choices behind those routes.

## macOS runs OrbStack, not Docker Desktop

macOS cannot run containers natively and needs a Linux VM, so the runtime is a real choice here.
WSL takes Docker Desktop because Windows offers no comparable alternative and that machine
already has it. On macOS the choice is open, and Docker Desktop requires a paid license for
commercial use.

OrbStack bundles the Docker CLI, Compose, Buildx and shell completions. Do not install Homebrew's
`docker`, `docker-completion`, `docker-buildx` or `docker-compose` formulas alongside it. They
create version conflicts and fragile symlinks over binaries OrbStack already provides. Kubernetes
tooling is a separate Homebrew concern, declared in `install/packages.yml` so Arch gets it too.

OrbStack installs its binaries at `/Applications/OrbStack.app/Contents/MacOS/xbin/`. `docker
compose` and `docker buildx` resolve as CLI plugins only once the Docker config names that
directory in `cliPluginsExtraDirs`. That is the `orbstack-docker-plugins` row of
`install/system.yml`, so `dotfiles plan` reports it when it is missing and `dotfiles apply` merges
it into whatever else the config holds. `plan.Stage` orders the work, and it puts
`SYSTEM_CONFIG` after `SYSTEM_APPS`, so the row converges after the OrbStack cask installs. A
plugin directory that does not exist yet is nothing to point at.

Some programs never read the Docker context. One is a Go test that starts a container through
testcontainers. It looks for the daemon in `DOCKER_HOST`, then at Docker's default socket,
`/var/run/docker.sock`. OrbStack links that default socket to its own only where its install had
admin access. Where the link is missing, point `DOCKER_HOST` at the socket that
`docker context inspect orbstack --format '{{.Endpoints.docker.Host}}'` prints. A CI runner's
default socket works unchanged. This is a setting of the machine, so no repo changes for it.

## Arch talks to the daemon directly

Linux runs containers natively, so there is no VM and nothing to choose. Socket access without
sudo comes from the `docker` group membership declared in `install/system.yml` and converged by
`dotfiles system apply`. Never add the group with `usermod` by hand — the declaration is what
makes the membership survive a rebuild.

## WSL borrows the Windows engine

WSL does not run its own Docker Engine. The distro borrows the CLI and daemon from Docker Desktop
on the Windows side. Two engines competing for one distro is the thing being avoided: Docker
Desktop already runs one in its own utility VM and shares it across every enabled distro. Every
Docker Engine entry in `install/packages.yml` therefore declares `excludes_virtualization: wsl`, and
`install/wsl/docker-repo.sh` exits early when it detects WSL.

The exclusion has to be a declaration. Filtering the packages out with a `grep -v` in the WSL
package script keeps them off the machine while leaving them declared, so `check` reports them
missing forever.

Enable the integration in **Docker Desktop → Settings → Resources → WSL Integration**, toggle the
Ubuntu distro, then Apply & Restart. The CLI appears at
`/mnt/wsl/docker-desktop/cli-tools/usr/bin/` and goes on the distro's `PATH`.

Until that toggle is on, Ubuntu's own `/usr/bin/docker` stub answers instead. It exists only to
print the "could not be found in this WSL 2 distro" hint, and it exits 1 for every subcommand —
including `docker completion zsh`. That is why `cache_generate` in `.zshrc` records a failure marker
for it rather than retrying the generator in every shell. Enabling the integration changes what
`docker` resolves to, the marker stops matching, and completion regenerates on the next shell.

### The native engine inside WSL is a deliberate departure

Docker Desktop's license is per-seat for commercial use, so a managed machine may not have it. The
alternative is a native engine inside the distro: run `install/wsl/docker-repo.sh` past its WSL
guard, install `docker-ce` and the plugins by hand, and enable systemd so `systemctl start docker`
works.

```ini
# /etc/wsl.conf
[boot]
systemd = true
```

Systemd takes effect after `wsl --shutdown` from Windows and needs WSL 0.67.6 or newer. Nothing in
the installer supports this path.

## Arch prunes daily and caps the build cache

Docker never deletes an image, a build layer or a volume on its own, so a development machine
fills its root filesystem with test images, per-branch tags and build cache. Two declarations in
`install/system.yml` bound it, each doing the half the other cannot.

`/etc/docker/daemon.json` caps BuildKit's cache at 60 GB. BuildKit already garbage-collects, but
its default cap is a share of the disk too large ever to trim on a workstation root. The cap sits
high on purpose: an evicted layer is rebuilt on the next build, so a tight cap costs build time in
exactly the loop the cache exists for.

Each day, `docker-prune.timer` removes what the cap leaves behind. It removes the images, stopped
containers and build cache that went unused for a week. It then removes every anonymous volume
that no container references. Anonymous volumes arrive by the hundred on a busy day, and a weekly
run would keep a week of them on the root filesystem. Named volumes hold development databases, so
`docker volume prune` runs without `--all` and never reaches them.
The `until` filter means different things per object: last use for build cache, but the upstream
build date for an image. So an image nothing runs is removed once it is a week old, however
recently it was pulled, and is pulled again on next use.

Neither takes effect until dockerd restarts and systemd reloads, which a reboot does. The file
provider writes files and restarts nothing.

## Completions are generated from the CLI

`.zshrc` generates the zsh completion with `docker completion zsh` and writes it to
`$XDG_CACHE_HOME/zsh/functions/_docker`, where compinit indexes it and zsh autoloads the body on
the first Tab. Neither Homebrew nor OrbStack installs a `_docker` on fpath, and the compose plugin
ships no completion of its own. The generated one covers `docker compose` as well. Where a package
does supply `_docker`, the generated copy wins, because that directory is prepended to fpath and
the first match is the one compinit takes.

## Config lives under XDG

`.zshrc` exports `DOCKER_CONFIG="$XDG_CONFIG_HOME/docker"`, which also moves the plugin directory
to `$DOCKER_CONFIG/cli-plugins/`.
