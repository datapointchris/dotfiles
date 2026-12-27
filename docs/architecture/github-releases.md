# GitHub Releases

A tool declared under `github_releases` in `install/packages.yml` installs from a
prebuilt binary its project published on a release. Three modules carry it, and
their docstrings are the account of the mechanism:
`src/dotfiles/providers/releases.py` names what each release publishes,
`src/dotfiles/providers/ghrelease.py` installs one, and
`src/dotfiles/github_release.py` holds the asset and checksum rules the offline
bundler shares. This page holds the decisions those docstrings do not.

## Why asset naming is code, not `packages.yml`

**Rejected twice:** a `url_pattern` field with a placeholder vocabulary.

```yaml
# Rejected
github_releases:
  - name: <tool>
    url_pattern: "{repo}/releases/download/{version}/{name}_{version}_{platform}_{arch}.tar.gz"
```

Measure the proposal against every entry before believing it. Most asset names do
fit a vocabulary, and two more placeholders would take all but a handful. Those
few defeat it outright — an architecture spelled one way per OS, a capitalization
nothing else uses, an archive format nothing else uses. Read them side by side in
`providers/releases.py`.

The half-measure is what was actually paid for. `binary_pattern` and `install_dir`
rode along on nearly every entry in this section while no reader gated on either,
and both drifted into naming assets that did not exist. `dotfiles tool-sets check`
rejects them here for that reason: a field that only looks like configuration
reads as authoritative to whoever edits the file next.

## Pinning exists for a machine upstream has broken

Latest is the default, and almost every entry wants it.

A `version:` earns its complexity operationally rather than theoretically. A
machine has to be able to hold a known-good release while upstream is broken. An
older distro has to be able to run an older build than every other machine.

**Rejected:** always latest, with a pin spelled by editing the installer. The cost
showed up in the data — constraint fields sat on four entries no code read, one of
them eight versions stale.

## One install path per binary takes two independent measurements

A tool declared here while a package manager also ships it is not one install
path. It is two, and a version check then agrees with whichever copy answers
first. syncthing was that case.

Closing it needs two mechanisms, and no single module pairs them up because each
knows only its own end. **Provenance** narrows the question from "is a syncthing
installed" to "is the one this declaration asks for installed", in
`evidence.by_release`. **Displacement** declares the package name a release took
over from, in `catalog.GithubRelease.supersedes`, and refuses to install beside
it. Provenance alone reports the machine honestly and converges nothing.
Displacement alone has no measurement to fire on.

Displacement also runs after the install. A copy still on PATH that a
`supersedes` row names is removed by a plain `apply`, with the installer that
put it there. The row is the authorization, so no run has to judge it. A bare
row names a system package that conflicts with the release (`syncthing`), and
blocks the install until `--force` removes it. A row prefixed with its installer
names a copy that conflicts with nothing (`cargo:abtop`, `npm:@taplo/cli`,
`brew:gh`). The release installs beside it, and the same `apply` removes it
once the install is done. A removal planned before the install would take the
only copy if the install then failed. Any other second copy on PATH is reported
for a person to remove.

`go install` and a release download keep no receipt, so nothing can be asked who
put a file there. Their rows name the file instead: `go:actionlint` is the
`actionlint` binary in `~/.local/share/go/bin`, and `release:<name>` is a plain file in
`~/.local/bin`. That also covers a replacement under a new name, which never
puts a second copy of anything on PATH. jactionlint replaced actionlint that
way. A link is never deleted this way, because `~/.local/bin` also holds uv's
links and the ones this repo deploys. A `uv:` row names a tool by its package,
and its receipt lists the scripts `uv tool uninstall` deletes, whatever their
names.

When a tool retires with nothing in its place, no entry is left to carry its
`supersedes` row. Deleting its entry alone leaves the copy on every box, because
nothing uninstalls a uv tool or a file that no entry declares. So its row goes
in the top-level `retired` list of `packages.yml`, in the same spelling. Every
box's next `apply` then removes the copy through the same removal. `check`
reports a retired copy still present as drift that `apply` repairs. The list
takes `go:`, `release:`, `uv:`, `cask:` and `mas:` rows only, because those are
the copies found by name. A cask is found by its Caskroom directory and an App
Store app by its id in `mas list`. Every other installer's copy is found beside
the entry that replaces it, and a retired row has none. `load` refuses a row
that an entry also installs, because `apply` would install it and remove it
again on every run.

macOS installs Pages, GarageBand and three more App Store apps on every new Mac,
and the same list removes them. Those rows never leave, because the next new Mac
brings the apps back. `mas uninstall` needs root, so a retired App Store row is a change that
needs a password.

## Verification defends the transfer, not the publisher

Every download is checked against the SHA-256 the release published, before
extraction. An entry whose upstream publishes no checksums file, or one that does
not name the asset, declares that in `packages.yml`; `catalog.CHECKSUM_STATES`
says why the exceptions are separate values.

A declared exception still verifies wherever GitHub has a digest for the asset.
The release API reports one for every asset uploaded since GitHub began computing
them, and it arrives over the same TLS connection from the same release as a
checksums file would, so it defends the same transfer. Only an asset older than
that installs unverified.

The declaration is not this section's alone. `go_tools`, `cargo_packages` and
`winget_packages` carry the same field for the assets a bundle downloads for
them, and [Offline Bundles](offline-bundles.md) is where that side is described.
The command below measures all four, so its count is larger than this page's
subject.

```bash
uv run pytest tests/install/test_release_urls.py --e2e -k verifies
```

**What this defends against.** A corrupted, truncated or intercepted download,
given that the digests arrive over TLS from the same release. Not a compromised
publishing account, which can rewrite the checksums file alongside the asset. That
needs a signature verified against a key distributed out of band.

## What is deliberately not here

- **Signature verification** for the releases that publish one. Worth having; not
  done.
- **Rollback.** Idempotency plus a pin covers the need.
- **Per-tool install scripts.** A new tool adds a function to `releases.py`.

## Related

- [Package Management](package-management.md)
- [Shell Libraries](shell-libraries.md)
