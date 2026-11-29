#!/bin/sh
# Bootstrap `dotfiles` onto a machine that has nothing.
#
# The one file in this repo that runs before anything is installed, which is why
# it is POSIX sh, sources nothing, and is short enough to read in full before
# running it. It stages an offline bundle if one is present, puts uv on the box,
# installs the engine as a uv tool, and stops — printing the `dotfiles` commands
# that converge the machine rather than running one.
#
#   ./install.sh
#   ./install.sh --offline
#
# It ended in `exec dotfiles apply` until a bare `./install.sh` on a WSL box whose
# `~/.env` already named it went straight into a half-hour networked run nobody
# had asked to start, and hung mid-download behind the work firewall with no plan
# ever having been shown. Getting the CLI onto a machine and converging that
# machine are separate decisions, so they are separate commands.
#
# What the box is lives in ~/.config/dotfiles/profile.yml, which the CLI reads
# and checks. This script parses no YAML: where the profile is absent, the hand-off
# prints the command that writes it.
set -eu

OFFLINE=""
STAGING="${DOTFILES_BUNDLE:-${XDG_CACHE_HOME:-$HOME/.cache}/dotfiles/staged}"
BUNDLE=""

die() {
  echo "install.sh: $*" >&2
  exit 1
}

require() {
  command -v "$1" >/dev/null || die "$1 is required — install it with the OS package manager, then re-run"
}

# Stamped names sort as time does, so the last match across every directory is
# the newest archive. Ranked across all of them rather than taking the first that
# holds any: a download writes into the cache, and no first-directory-wins order
# can rank that against a copy carried in beside the checkout.
newest_bundle() {
  # Sorted by basename and the last taken, rather than compared with `>`, which
  # POSIX leaves undefined for `[`. The name is emitted beside the path so the
  # ordering is the stamp's and not the directory's.
  for dir in "${XDG_CACHE_HOME:-$HOME/.cache}/dotfiles/bundles" . "$HOME"; do
    for path in "$dir"/dotfiles-offline-*.tar.gz; do
      if [ -f "$path" ]; then printf '%s\t%s\n' "${path##*/}" "$path"; fi
    done
  done | sort | tail -n 1 | cut -f2
}

# The newest staged bundle, which is the one the CLI's own resolver would read
# first. `bin/uv` and `wheels/` are the two things this script needs out of one,
# and both come from this bundle alone — there is no falling through to an older
# one here, which is safe only because `create_bundle.build` calls `add_uv` and
# `add_wheels` on every bundle, sparse included.
staged_bundle() {
  for path in "$STAGING"/*; do
    if [ -f "$path/manifest.txt" ]; then printf '%s\t%s\n' "${path##*/}" "$path"; fi
  done | sort | tail -n 1 | cut -f2
}

# Where one archive unpacks to: its name without the suffix. Named after the
# archive so a machine can say which bundle a staged file came from.
bundle_stem() {
  name="${1##*/}"
  printf '%s' "${name%.tar.gz}"
}

usage() {
  cat <<'EOF'
Usage: ./install.sh [--offline]

Puts uv and the dotfiles CLI on this machine and stops. Converging the machine
is `dotfiles apply`, which this prints and never runs; selectors and every other
flag belong to the CLI: `dotfiles apply --help`.

  --offline        Stage the bundle from ./ or ~/ and install uv and the CLI from it
                   with no network, then print the apply line with --offline
EOF
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    # The one flag that is genuinely the bootstrap's: it decides where uv and the
    # wheels come from, which is decided before any CLI exists to be told. Every
    # other flag names something about converging the machine, and that command
    # is now typed separately.
    --offline)
      OFFLINE=1
      shift
      ;;
    -h | --help) usage ;;
    *) die "unknown argument: $1 — phases and their flags live on \`dotfiles apply\`, which this prints" ;;
  esac
done

if [ "$(id -u)" -eq 0 ] && [ "${DOTFILES_DOCKER_TEST:-}" != "true" ]; then
  die "do not run this as root"
fi

require tar
# The checkout this script sits in, or the base a bundle carries, which holds no
# git history.
DOTFILES_DIR=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel 2>/dev/null) || DOTFILES_DIR=$(dirname -- "$0")
[ -f "$DOTFILES_DIR/install/packages.yml" ] || die "$DOTFILES_DIR is neither a dotfiles checkout nor a bundle's base"
PROFILE="${XDG_CONFIG_HOME:-$HOME/.config}/dotfiles/profile.yml"

# Unpacked here rather than by `dotfiles bundle stage`, because the CLI that
# would run that verb is the thing the bundle exists to install.
if [ -n "$OFFLINE" ]; then
  archive=$(newest_bundle)
  if [ -n "$archive" ]; then
    stem=$(bundle_stem "$archive")
    echo "staging $archive"
    # Into a scratch directory and moved, because the archive's single member is
    # named for the producer whatever the tarball is called — extracting in place
    # would land every bundle on one directory of that name.
    #
    # The member is found by its manifest rather than by its name, which is the
    # rule `offline_bundle.stage` uses. Naming it here made this the only reader
    # in the fleet that cared what the producer called it.
    #
    # The destination is removed after the extract succeeds, not before, so this
    # fails in the same order `offline_bundle.stage` does. Removing first means a
    # truncated archive reusing a name destroys the copy already staged under it,
    # on the one machine that cannot download another.
    rm -rf "$STAGING/.unpacking"
    mkdir -p "$STAGING/.unpacking"
    # bsdtar reads a `._name` member as AppleDouble metadata belonging to
    # `name`, and exits non-zero when it cannot apply it — having already
    # extracted every real member correctly. A bundle repacked on macOS carries
    # those sidecars, and this script runs before Homebrew is on the box, so
    # `tar` here is /usr/bin/tar rather than the GNU one a converged Mac has.
    # GNU tar takes the sidecar as an ordinary file and rejects the flag.
    if tar --version 2>/dev/null | head -n 1 | grep -q bsdtar; then
      tar --no-mac-metadata -xzf "$archive" -C "$STAGING/.unpacking"
    else
      tar -xzf "$archive" -C "$STAGING/.unpacking"
    fi

    member=""
    for candidate in "$STAGING"/.unpacking/*/; do
      [ -d "$candidate" ] || continue
      [ -z "$member" ] || die "$archive carries more than one directory, so it is not a dotfiles bundle"
      member="${candidate%/}"
    done
    if [ -z "$member" ] || [ ! -f "$member/manifest.txt" ]; then
      die "$archive carries no manifest.txt, so it is not a dotfiles bundle"
    fi

    # Whether the bundle was built for this box is the engine's check, which
    # compares bundle.json's machine with the profile's on the first apply.
    #
    # A sparse bundle omits what its premise says the target already had, and its
    # machine cannot check that premise: two boxes share one, so the comparison
    # passes for the twin. The CLI compares `built_for` against this
    # box's discriminator, which is a hostname or a blake2b digest depending on a
    # coordinate declared in YAML — not a thing to resolve in POSIX sh.
    #
    # So the bootstrap takes full bundles only. A rebuild is the state where the
    # machine has least, which is the state a sparse bundle serves worst, and the
    # recovery is one command once the CLI it installs exists.
    completeness=$(sed -n 's/.*"completeness"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$member/bundle.json" 2>/dev/null | head -n 1)
    if [ "$completeness" = "sparse" ]; then
      rm -rf "$STAGING/.unpacking"
      die "$archive is sparse, and the bootstrap installs from a full bundle. Stage it after: dotfiles bundle stage $archive"
    fi

    rm -rf "$STAGING/${stem:?}"
    mv "$member" "$STAGING/$stem"
    # `rm -rf`, not `rmdir`: the member is discovered rather than named, so the
    # scratch directory legitimately holds whatever else the archive carried, and
    # under `set -eu` a non-empty one would kill the run after a correct stage.
    rm -rf "$STAGING/.unpacking"
  fi
  BUNDLE=$(staged_bundle)
  [ -n "$BUNDLE" ] || die "offline: no bundle in ${XDG_CACHE_HOME:-$HOME/.cache}/dotfiles/bundles, ./ or ~/, and nothing staged under $STAGING
  fetch one on a machine with a network: dotfiles bundle download"
fi

# Kept, because the hand-off at the bottom has to say whether the *next* shell
# will find the CLI. This script prepending a directory to its own PATH says
# nothing about the shell the person types the printed command into.
INHERITED_PATH="$PATH"
PATH="$HOME/.local/bin:$PATH"
export PATH

# Git Bash is the only shell this script meets on Windows, and `uname -s` answers
# `MINGW64_NT-…` there. MSYS_NT and CYGWIN_NT are the same family reached through
# a different emulation layer, and no Linux kernel reports any of the three.
#
# The list is written out here rather than shared with `coordinates.detect()`,
# which matches the same prefixes: this script imports nothing, which is the whole
# reason it is POSIX sh and readable in one sitting. Two sites deriving one fact
# is how they come to disagree, so `tests/shell/test_install_handover.py` asserts
# these two agree — a divergence then fails in CI rather than on the one box in
# the fleet nobody else can reach.
UV=uv
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*) UV=uv.exe ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

# The uv release the uv-pre-commit hook's rev names, which `toolchain.pinned_uv`
# reads too, so the bootstrap and the first apply agree on one uv.
uv_pin() {
  sed -n '\#repo: https://github.com/astral-sh/uv-pre-commit$#{n;s/^[[:space:]]*rev:[[:space:]]*v\{0,1\}\([0-9.]*\)[[:space:]]*$/\1/p;}' \
    "$DOTFILES_DIR/.pre-commit-config.yaml"
}

# The archive astral builds for this machine, as `toolchain.uv_archive` names it.
uv_archive() {
  case "$(uname -m)" in
    x86_64 | amd64) arch=x86_64 ;;
    aarch64 | arm64) arch=aarch64 ;;
    *) die "astral publishes no uv archive install.sh knows for $(uname -m)" ;;
  esac
  if [ "$UV" = uv.exe ]; then
    echo "uv-$arch-pc-windows-msvc.zip"
  elif [ "$(uname -s)" = Darwin ]; then
    echo "uv-$arch-apple-darwin.tar.gz"
  else
    echo "uv-$arch-unknown-linux-gnu.tar.gz"
  fi
}

# The pinned release's archive from astral's mirror, the host `toolchain.UV_RELEASES`
# names, placed only once it matches the sha256 published beside it. astral's
# installer scripts check the archive against hashes they carry, but piping one
# into a shell runs the script itself unchecked.
bootstrap_uv() {
  version=$(uv_pin)
  [ -n "$version" ] || die "$DOTFILES_DIR/.pre-commit-config.yaml pins no uv release in its uv-pre-commit hook"
  asset=$(uv_archive)

  require curl
  fetched=$(mktemp -d)
  trap 'rm -rf "$fetched"' EXIT
  release="https://releases.astral.sh/github/uv/releases/download/$version/$asset"
  curl -fsSL "$release" -o "$fetched/$asset" || die "could not download $release"
  curl -fsSL "$release.sha256" -o "$fetched/$asset.sha256" || die "could not download $release.sha256"
  published=$(cut -d' ' -f1 <"$fetched/$asset.sha256")
  actual=$(sha256_of "$fetched/$asset")
  if [ -z "$published" ] || [ "$actual" != "$published" ]; then
    die "$asset is $actual, where astral publishes ${published:-nothing}; refusing to install it"
  fi

  mkdir -p "$fetched/unpacked" "$HOME/.local/bin"
  if [ "$UV" = uv.exe ]; then
    # Expand-Archive, because packages.yml declares no winget `unzip`, and Git
    # Bash's tar reads no zip.
    require powershell
    powershell -NoProfile -Command "Expand-Archive -LiteralPath '$(cygpath -w "$fetched/$asset")' -DestinationPath '$(cygpath -w "$fetched/unpacked")'"
    cp "$fetched/unpacked/uv.exe" "$fetched/unpacked/uvx.exe" "$HOME/.local/bin/"
  else
    tar -xzf "$fetched/$asset" -C "$fetched/unpacked"
    cp "$fetched/unpacked/${asset%.tar.gz}/uv" "$fetched/unpacked/${asset%.tar.gz}/uvx" "$HOME/.local/bin/"
  fi
  rm -rf "$fetched"
  trap - EXIT
}

if ! command -v uv >/dev/null; then
  if [ -n "$OFFLINE" ]; then
    [ -x "$BUNDLE/bin/$UV" ] || die "offline: the staged bundle carries no bin/$UV"
    mkdir -p "$HOME/.local/bin"
    cp "$BUNDLE/bin/$UV" "$HOME/.local/bin/$UV"
  else
    bootstrap_uv
  fi
fi

if [ -n "$OFFLINE" ]; then
  # Wheels from the bundle, and no interpreter download: uv resolves whichever
  # python already on the box satisfies requires-python, and says so when none
  # does. Nothing here second-guesses that — a wrong answer about the floor is
  # worse than uv's own error.
  set -- --offline --no-index --find-links "$BUNDLE/wheels" --no-python-downloads
else
  set --
fi

# The engine is the bundle's wheel where the bundle carries one, beside the base it
# deploys, which the CLI then reads from the data directory. Otherwise it is built
# from this checkout.
WHEEL=""
if [ -n "$OFFLINE" ]; then
  for candidate in "$BUNDLE"/engine/dotfiles-*.whl; do
    if [ -f "$candidate" ]; then WHEEL="$candidate"; fi
  done
fi
if [ -n "$WHEEL" ]; then
  [ -d "$BUNDLE/base" ] || die "offline: $BUNDLE carries an engine and no base"
  BASE="${XDG_DATA_HOME:-$HOME/.local/share}/dotfiles/base"
  rm -rf "$BASE.unpacking"
  mkdir -p "$BASE.unpacking"
  cp -R "$BUNDLE/base/." "$BASE.unpacking/"
  rm -rf "$BASE"
  mv "$BASE.unpacking" "$BASE"
  DOTFILES_DIR="$BASE"
fi

# `uv tool install` never reads uv.lock, so the lock CI tests is handed over as
# constraints. A pinned URL goes in as an override instead, because uv refuses a
# constraint whose URL differs from the one the package declares. The flags are
# `uv_lock.EXPORT`'s, carried here because this runs before that module exists.
LOCKED=$(mktemp -d)
trap 'rm -rf "$LOCKED"' EXIT
uv export "$@" --frozen --no-default-groups --no-emit-workspace --no-hashes --no-header --no-annotate --directory "$DOTFILES_DIR" >"$LOCKED/exported.txt"
grep -v ' @ ' "$LOCKED/exported.txt" | grep '==' >"$LOCKED/constraints.txt" || true
grep ' @ ' "$LOCKED/exported.txt" >"$LOCKED/overrides.txt" || true
# An override here carries no extras, where `uv_lock.parse` adds them. A git
# dependency declared with extras would install without what they bring.
# An empty file is left out because uv warns about one.
for held in constraints overrides; do
  if [ -s "$LOCKED/$held.txt" ]; then
    set -- "$@" "--$held" "$LOCKED/$held.txt"
  fi
done

# A tool install rather than an editable one, so a commit reaching the checkout
# changes nothing until an apply rebuilds the engine from it. The build reads an
# export of HEAD with src/dotfiles/built_from.txt written into it, as
# `installed_engine.stamped_copy` builds, because uv_build has no dynamic
# version. So the checkout never holds the stamp, and an edit nobody committed
# never reaches the engine.
if [ -n "$WHEEL" ]; then
  uv tool install "$@" --force "$WHEEL"
else
  require git
  mkdir "$LOCKED/base"
  git -C "$DOTFILES_DIR" archive --format=tar HEAD | tar -x -C "$LOCKED/base"
  git -C "$DOTFILES_DIR" rev-parse HEAD >"$LOCKED/base/src/dotfiles/built_from.txt"
  uv tool install "$@" --force "$LOCKED/base"
fi

# uv reports success having written the entry point somewhere this shell cannot
# see it, when XDG_BIN_HOME points elsewhere. Catching it here names the cause;
# the alternative is `dotfiles: not found` from a shell the person reaches later,
# with nothing left to say which run put it there.
ENTRY_POINT=$(command -v dotfiles) || die "installed, but 'dotfiles' is not on PATH — check \`uv tool dir --bin\`"
BIN_DIR=$(dirname -- "$ENTRY_POINT")

APPLY=""
if [ -n "$OFFLINE" ]; then
  APPLY=" --offline"
fi

echo
echo "dotfiles is installed. Nothing else on this machine has changed yet."
echo
echo "Converge it with:"
echo
# Only where it is needed, and first, because it is the line without which the
# two below say `command not found` — uv writes the entry point to a directory a
# machine this fresh has no reason to have on PATH yet.
case ":$INHERITED_PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "  export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac
# The profile says what the box is, and nothing converges without it.
if [ ! -f "$PROFILE" ]; then
  echo "  dotfiles profile init --machine <this box's name> --platform <its platform bundle>"
fi
echo "  dotfiles plan$APPLY"
echo "  dotfiles apply$APPLY"
echo
echo "plan says what apply would change, and neither needs this script again."
echo "Stop part way with --through STAGE; dotfiles profile show names them."
