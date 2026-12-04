# Restricted Networks

One machine sits behind a firewall that blocks most of what an install reaches
for. Everything here is built for that machine, and none of it is proxy or
registry-mirror configuration.

## Find out what is actually blocked

`dotfiles network check` walks every URL the install touches and reports a
pass/fail line per host. Run it on the restricted machine first. The answer is
rarely "the internet is blocked" and usually "GitHub release assets are blocked
but the API is not", which changes what you have to carry in.

The check then reads the machine's `[network] blocked` list and says where the two
disagree. A `declared` row names each listed host and the items whose version
check or download reaches it. An `undeclared` row is a host that refused but is
not listed, so an apply would ask it and fail. An `answered` row is a listed host
that answered, so an apply takes from the bundle what the network would serve.

Where the box declares `[bundle_service]`, the check adds one row for it. It
sends one signed `GET` and reads the service as accepted, refused or unreached.
The refused row names the refusal, such as a wrong secret or a clock past the
allowed skew.

Pass `--output <path>` to render the run somewhere outside the repo. Keep it
under `$XDG_STATE_HOME` to diff two runs after the firewall rules change.
`src/dotfiles/commands/network.py` holds why that flag has no default, and
`tests/install/test_network.py` fails the suite if a rendered run is ever
tracked.

Note what the check looks like from the other side. It is a burst of requests to
distinct external hosts and it classifies TLS interception, so it reads as egress
mapping to anything watching. Run it when you need the answer, not on a schedule.

## The config names what this network blocks, and one apply routes around it

This box is only partly blocked. Its config, deployed from the box's local
overlay at `~/.config/dotfiles/local-overlay/`, lists the hosts it refuses
under `[network] blocked`. `dotfiles network check` probes the hosts the plan
reaches. It names a refused host the list leaves out, and a listed host that
answers.

Each item reaches two hosts, and the apply routes them apart. An item whose
download reaches a listed host installs from the staged bundle. Everything else
installs from the network, as it would anywhere. A release tool's assets are
blocked, but its version check goes to `api.github.com`. So it is measured against
the newest release while its bytes come from the bundle.

That makes the whole box one command:

```bash
dotfiles apply
```

Online, the apply keeps the box's engine and base. Only `dotfiles apply --offline`
moves them to the newest staged bundle's, as the hand-carried install below shows.

apt is asked what is behind, plugin checkouts are pulled, and TPM and lazy sync
over git. rustup, Go and node install from their own hosts, and uv comes from the
bundle. The run opens with a `network` line counting the blocked hosts and saying
how many items go to the bundle and how many to the network. The apply also asks
the bundle service, in the same run, for each bundle item that is missing or
behind. It asks only for items that no staged bundle carries.

`--offline` keeps the list, installs blocked items only from what is staged, and
asks no bundle service. Such an item then gets a row naming the blocked host and
the bundle it needs. Where the list is empty or absent, `--offline` counts every
host as blocked and asks no network.

## Move this box onto the bundle service in six steps

Run these on the restricted box, in order.

1. **Bring the engine to a release that has `dotfiles bundle request`.** On a box
   that still holds its clone, pull it:

   ```bash
   dotfiles update
   ```

   Once the box runs from its bundle, it holds no clone for `update` to pull.
   That box takes the new engine from a bundle carried across by hand, as the
   section below says.

2. **Name the service in the local overlay's config.** In
   `~/.config/dotfiles/local-overlay/configs/common/.config/dotfiles/config.toml`,
   replace the `[remote]` table, and every `[remote.*]` table under it, with:

   ```toml
   [bundle_service]
   url = "https://<service>/api/v1/bundle-requests"
   request_bundle_when_blocked_items_are_behind = true
   ```

   Then deploy it with `dotfiles symlinks apply`. Until this step a leftover
   `[remote]` table only warns, so nothing breaks in between.

3. **Place the secret.** Where the service's signers are kept, decrypt the signer
   filed under this box's `machine:` name. The repo that deploys the service
   says where its secrets file sits and how it names a signer's key. On this box,
   paste the secret at the prompt. The prompt does not echo:

   ```bash
   dotfiles bundle secret set
   ```

   The command writes `~/.local/state/dotfiles/bundle-service-secret` at mode
   0600. The service files the same secret under this box's `machine:` name.

4. **Rename the secret's row in the local overlay's `install/flags.yml`.** The
   `required_files` row named `remote-hook-secret` becomes:

   ```yaml
   - name: bundle-service-secret
     path: ~/.local/state/dotfiles/bundle-service-secret
     description: The secret that signs this box's every call to the bundle service
     consumers: [src/dotfiles/bundle_service.py]
     backed_up: false
     restore: "carried from the store that holds the bundle service's signers, never from a backup; pipe it to: dotfiles bundle secret set"
   ```

5. **Check the service accepts this box.**

   ```bash
   dotfiles network check
   dotfiles bundle request --dry-run
   ```

   The service row reads accepted. The dry run prints the document a request
   would send, after the redaction gate, and sends nothing.

6. **Remove what the file-server exchange left.** `~/.config/ifiles` holds the
   file server's FileBrowser token.

   ```bash
   rm -f ~/go/bin/ifiles
   rm -rf ~/.config/ifiles
   rm -f ~/.local/state/dotfiles/remote-hook-secret
   which -a ifiles   # prints nothing
   ```

## The apply asks the bundle service for what no staged bundle carries

This box's config turns on `request_bundle_when_blocked_items_are_behind`. When
the apply finds blocked items missing or behind, and no staged bundle carries
them, it sends one signed request naming those items. The box's status rides
inside the request, so the build leaves out what is already current. Each step
is a log line: accepted, queued, building, ready, downloading, verified, staged.
The apply measures those items again against the new bundle and installs them in
the same run.

`dotfiles apply --request-bundle` asks on a box whose config leaves the key off,
and asks under `--offline` too. `dotfiles bundle request` asks without applying:

```bash
dotfiles bundle request              # everything the status shows behind
dotfiles bundle request --entry duf  # or only what is named
dotfiles bundle request --dry-run    # print the document, send nothing
```

When a request ends without a bundle, the apply prints why and `ask again:
dotfiles bundle request`, then installs the rest. A missing secret never fails an
apply. A failed build prints the builder's error and the end of its log. Nothing
calls the service between requests, because this box's egress is monitored. A
repeating call reads as a beacon there. `docs/architecture/offline-bundles.md`
holds the protocol and every ending.

Each bundle keeps its own directory instead of merging into one, which is what
lets a sparse build carry a difference alone. `dotfiles bundle prune --help` says
which archives that pins against the retention limit.

**Nothing but packages and versions leaves that machine.**
`src/dotfiles/publishing.py` is the account of both guards standing in front of
the status document — why an allowlist, why a second gate behind it, and why one
row is withheld rather than the whole document refused.

The offline install is rehearsed end to end by
`uv run pytest tests/e2e --docker -k offline`, which builds a bundle, blackholes
the hosts this box's config lists in a container, and asserts the install
converges. `tests/e2e/harness.py` reads the list from that config rather than
keeping its own. In the same container an apply asks
`tests/reference_bundle_service.py` for a bundle and installs what comes back.
Change the bundle format or the protocol, and that is what catches it.

## Carry a bundle across by hand where no service answers

`dotfiles bundle create` writes one tarball for a machine that is not the one
running it. `src/dotfiles/create_bundle.py` says what goes into it, and
`dotfiles bundle create --help` says why neither `--profile` nor `--arch` has a
default. The profile is a copy of the restricted box's own
`~/.config/dotfiles/profile.yml`.

The bundle carries the bootstrap as well as the tools: `uv` for the target
platform, and a wheelhouse holding the CLI's own dependency closure. Without
those the blocked machine unpacks an archive it has no way to install from, which
is the one failure the whole arrangement exists to prevent.
`create_bundle.add_wheels` says why every wheel for every supported interpreter
goes in rather than one chosen here.

```bash
dotfiles bundle create --profile wsl-work-profile.yml --arch x86_64 --print-path
```

An archive's name carries a UTC stamp, so `--print-path` puts the finished path on
stdout for a pipeline. It prints after the cache prune, so nothing downstream
reads an archive still being written. Carry the file across, then on the
restricted box:

```bash
dotfiles bundle stage ~/Downloads/<archive>.tar.gz
dotfiles apply --offline
```

`bundle stage` unpacks without installing, which is what `bundle check` and
`bundle show` read. It also takes a tarball from a path the apply's search does
not reach. The apply skips the unpacking of an archive already staged.

The builder is Python rather than shell because of that name. A bash function has
no return value, so "produce a tarball and tell the caller what it is called" has
no direct expression there. `tests/install/test_create_bundle.py` covers the
logic and needs neither a network nor a container.

To read back what an apply did, run `dotfiles report latest` on the restricted
box. The record says what the run decided, and `dotfiles logs` prints what it ran.
Neither leaves the box.

On a machine with no CLI yet the bootstrap comes first.
`./install.sh --offline` finds the newest archive in the download
cache, beside the checkout or in `$HOME`, unpacks it under
`$XDG_CACHE_HOME/dotfiles/staged/`, installs uv and the CLI from it with no index
at all, and prints the apply line above. The flag means a different thing on
each. The bootstrap takes uv and the wheels from the bundle. The apply takes only
blocked items from it and asks no bundle service.

## Windows tools when winget is blocked

The bundle carries them, the same way it carries every other category.

Each `winget_packages` row in `install/packages.yml` names a GitHub repo and
asset alongside the Store id, so one declaration is installable two ways.
`bundle create --profile` for the Windows box stages the `.exe` from the
release and verifies it against the published checksum.
`src/dotfiles/providers/winget.py` says which source a run prefers and why that
is decided by what arrived rather than by a mode.

Several of those projects publish no Windows checksum at all. That is stated per
tool rather than passed over, so what was and was not verified stays visible in
the build output.

**Bootstrapping that box runs from the bundle too.** `install.sh` reads
`uname -s`, answers `uv.exe` under Git Bash, and copies `$BUNDLE/bin/uv.exe` onto
PATH, which is the name a Windows bundle stages. With a network but no bundle it
downloads the pinned release's Windows zip and its `.sha256` from
`releases.astral.sh`, astral's mirror of the GitHub releases, which this network
does not block. It unpacks the zip with PowerShell's `Expand-Archive` only once the
two agree. See
`docs/reference/rebuilding-a-machine.md` for what a first install needs.

## Why the Neovim setup does not need any of this

Neovim uses native LSP rather than Mason, so opening an editor does not reach
`raw.githubusercontent.com` at all. Language servers arrive through
`npm_globals` and `uv_tools` in `install/packages.yml` like every other tool,
which means the bundle above already carries them. There is nothing
Neovim-specific to arrange.
