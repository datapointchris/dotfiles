#!/bin/sh
# Bootstrap `dotfiles` onto a machine that has its clone and nothing else.
#
# The one file in this repo that runs before anything is installed, which is why
# it is POSIX sh, sources nothing, and is short enough to read in full before
# running it. It puts uv on the box, installs the engine from this checkout as a
# uv tool, and stops — printing the `dotfiles` commands that converge the machine
# rather than running one.
#
#   ./install.sh
#
# A box with no clone needs none of this. Instead, run
# `uv tool install --force dotfiles --index datapointchris=<url>`, which installs
# the same engine with its base inside the package. <url> is the datapointchris
# row under uv_indexes in install/packages.yml.
#
# Getting the CLI onto a machine and converging that machine are separate
# decisions, so this prints `dotfiles apply` and never runs it. An apply is a long
# networked run, and it starts only once someone has read its plan and asked.
#
# What the box is lives in ~/.config/dotfiles/profile.yml, which the CLI reads
# and checks. This script parses no YAML: where the profile is absent, the hand-off
# prints the command that writes it.
set -eu

die() {
  echo "install.sh: $*" >&2
  exit 1
}

# 2 rather than die's 1, so a caller can tell an argument this script refuses
# from a bootstrap that ran and failed.
usage_error() {
  echo "install.sh: $*" >&2
  exit 2
}

require() {
  command -v "$1" >/dev/null || die "$1 is required — install it with the OS package manager, then re-run"
}

usage() {
  cat <<'EOF'
Usage: ./install.sh

Puts uv and the dotfiles CLI on this machine and stops. Converging the machine
is `dotfiles apply`, which this prints and never runs; selectors and every other
flag belong to the CLI: `dotfiles apply --help`.

Exits 0 once the CLI is installed, 1 when the bootstrap fails, and 2 for an
argument it does not take.
EOF
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h | --help) usage ;;
    *) usage_error "unknown argument: $1 — phases and their flags live on \`dotfiles apply\`, which this prints" ;;
  esac
done

if [ "$(id -u)" -eq 0 ] && [ "${DOTFILES_DOCKER_TEST:-}" != "true" ]; then
  die "do not run this as root"
fi

require tar
require git
DOTFILES_DIR=$(git -C "$(dirname -- "$0")" rev-parse --show-toplevel 2>/dev/null) || die "$(dirname -- "$0") is not a git checkout"
[ -f "$DOTFILES_DIR/install/packages.yml" ] || die "$DOTFILES_DIR is not a dotfiles checkout"
PROFILE="${XDG_CONFIG_HOME:-$HOME/.config}/dotfiles/profile.yml"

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
# these two agree — a divergence then fails in CI rather than on a Windows box
# that only its own owner can reach.
UV=uv
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*) UV=uv.exe ;;
esac

sha256_of() {
  if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

# The uv release the uv-pre-commit hook's rev names, which `toolchain.pinned_uv`
# reads too, so the bootstrap and the first apply agree on one uv. A rev frozen
# to a commit names its release in the `# frozen:` comment after it.
uv_pin() {
  sed -n '\#repo: https://github.com/astral-sh/uv-pre-commit$#{n;s/^[[:space:]]*rev:[[:space:]]*v\{0,1\}\([0-9.]*\)[[:space:]]*$/\1/p;s/^[[:space:]]*rev:[[:space:]]*[0-9a-f]\{40\}[[:space:]]*#[[:space:]]*frozen:[[:space:]]*v\{0,1\}\([0-9.]*\)[[:space:]]*$/\1/p;}' \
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
  bootstrap_uv
fi

# The build reads a shared clone of HEAD with src/dotfiles/built_from.txt written
# into it, as `installed_engine.stamped_clone` builds. So the checkout never holds
# the stamp, and an uncommitted edit never reaches the engine. The clone keeps
# every tag, which is where uv-dynamic-versioning reads the version.
LOCKED=$(mktemp -d)
trap 'rm -rf "$LOCKED"' EXIT
git clone --quiet --shared --no-checkout "$DOTFILES_DIR" "$LOCKED/dotfiles"
git -C "$LOCKED/dotfiles" checkout --quiet --detach "$(git -C "$DOTFILES_DIR" rev-parse HEAD)"
git -C "$DOTFILES_DIR" rev-parse HEAD >"$LOCKED/dotfiles/src/dotfiles/built_from.txt"

# `uv tool install` never reads uv.lock, so the lock CI tests is handed over as
# constraints. A pinned URL goes in as an override instead, because uv refuses a
# constraint whose URL differs from the one the package declares. The flags are
# `uv_lock.EXPORT`'s, carried here because this runs before that module exists.
set --
uv export --frozen --no-default-groups --no-emit-workspace --no-hashes --no-header --no-annotate --directory "$LOCKED/dotfiles" >"$LOCKED/exported.txt"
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
# changes nothing until `dotfiles update` rebuilds the engine from it.
uv tool install "$@" --force "$LOCKED/dotfiles"

# uv reports success having written the entry point somewhere this shell cannot
# see it, when XDG_BIN_HOME points elsewhere. Catching it here names the cause;
# the alternative is `dotfiles: not found` from a shell the person reaches later,
# with nothing left to say which run put it there.
ENTRY_POINT=$(command -v dotfiles) || die "installed, but 'dotfiles' is not on PATH — check \`uv tool dir --bin\`"
BIN_DIR=$(dirname -- "$ENTRY_POINT")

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
echo "  dotfiles plan"
echo "  dotfiles apply"
echo
echo "plan says what apply would change, and neither needs this script again."
echo "Stop part way with --through STAGE; dotfiles profile show names them."
