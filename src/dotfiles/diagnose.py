"""Why something is wrong, asked of the machine rather than guessed at.

A refusal arriving as the exception that caused it — `[Errno 26] Text file busy:
'/home/chris/.local/bin/ntfy'` — names the subject and discards everything needed
to act on it: which process holds the file, what manages that process, and what to
type next. Three commands answer all of it, and this module runs them rather than
leaving them to be typed by hand afterwards.

Three rules, in the order they were wanted.

**A probe never blocks.** Every one is bounded by `PROBE_TIMEOUT_SECONDS` and
goes through `processes.run`, so it lands in the event stream with its own timing
like any other call out of this process. Diagnosis runs when something has
already gone wrong, which is the worst possible moment to introduce a new way to
hang.

**A probe that cannot answer says so.** Silence is what would make a diagnosis
worse than none, because a reader cannot tell "nothing holds this file" from
"lsof is not installed" unless the second is written down. `unavailable` carries
that, and it is reported *beside* whatever was learned rather than instead of it.

**More is better here.** There are many moving parts, a run is usually read after
the fact, and the two costs are not symmetric: a cause that turns out to be
irrelevant costs one line, and a cause that was never gathered costs a session.

Nothing here raises. A diagnosis that threw would replace the failure being
explained with its own, which is the one outcome worse than saying nothing.
"""

from __future__ import annotations

import dataclasses as dc
import re
import shutil
from collections.abc import Iterable
from pathlib import Path

from dotfiles import paths
from dotfiles import processes
from dotfiles import providers
from dotfiles.coordinates import PackageManager
from dotfiles.providers import npm
from dotfiles.providers import syspkg
from dotfiles.providers import toolchain

PROBE_TIMEOUT_SECONDS = 5.0
"""Long enough for a package database, short enough that four of them in a row
cannot turn a failed item into a hung run."""


@dc.dataclass(frozen=True, slots=True)
class Diagnosis:
    """What the machine said about a failure, and what to type next.

    `cause` is a sentence about the world — what was true that made the write
    fail. `fix` is a command for this machine, generated from what was measured
    rather than written into a string somewhere. `unavailable` is every question
    that could not be asked, which is reported rather than dropped.
    """

    cause: str = ''
    fix: str = ''
    unavailable: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.cause or self.fix or self.unavailable)

    def lines(self) -> tuple[str, ...]:
        """The diagnosis as advice rows, most actionable first."""
        rows = []
        if self.cause:
            rows.append(self.cause)
        if self.fix:
            rows.append(f'run: {self.fix}')
        rows.extend(f'could not check — {why}' for why in self.unavailable)
        return tuple(rows)


def ask(argv: tuple[str, ...], about: str, absent_when: tuple[int, ...] = ()) -> tuple[str, str]:
    """One bounded, read-only question. Returns what it said and why it could not.

    Exactly one of the two is ever non-empty, and an empty pair means the command
    ran and had nothing to report — which is an answer, not a failure. That
    distinction is the whole point: "no process holds this file" and "there is no
    lsof here" reach a reader identically unless they are kept apart.

    `absent_when` names the exit codes that mean a clean "none", because several
    of these tools answer that with a failure code. `pacman -Qo` exits 1 for a
    file no package owns, and reporting that as an unavailable probe told a
    reader the check had broken when it had in fact succeeded and said no.
    """
    if not shutil.which(argv[0]):
        return '', f'{about}: {argv[0]} is not installed here'
    try:
        # QUIET, never DATA: DATA inherits the child's streams, so a probe's
        # answer would print itself in the middle of a check and arrive here
        # empty. It is the mode for a child whose stdout is the caller's, and a
        # probe's stdout is evidence.
        answered = processes.run(list(argv), output=processes.Output.QUIET, timeout=PROBE_TIMEOUT_SECONDS)
    except Exception as broke:  # noqa: BLE001 — a diagnosis must never replace the failure it explains
        return '', f'{about}: {argv[0]} raised {type(broke).__name__}'
    if answered.returncode == processes.TIMED_OUT:
        return '', f'{about}: {argv[0]} did not answer within {PROBE_TIMEOUT_SECONDS:g}s'
    if answered.returncode == processes.NOT_FOUND:
        return '', f'{about}: {argv[0]} could not be executed'
    if answered.returncode in absent_when:
        return '', ''
    if answered.returncode != 0:
        return '', f'{about}: {argv[0]} exited {answered.returncode}'
    return answered.stdout.strip(), ''


def process_holding(path: Path) -> tuple[str, str]:
    """The pid and name of whatever is executing `path`, if anything is.

    `lsof -t` rather than `fuser`, because it prints bare pids on stdout and
    `fuser` writes its pids to stderr with the path interleaved — parseable, but
    only by agreeing with a format nobody promised.
    """
    # lsof exits 1 when nothing has the file open, which is the common case and an
    # answer rather than a broken probe — the same convention `pacman -Qo` uses.
    pids, why = ask(('lsof', '-t', '-w', '--', str(path)), 'what is holding it', absent_when=(1,))
    if why or not pids:
        return '', why

    first = pids.splitlines()[0].strip()
    name, name_why = ask(('ps', '-o', 'comm=', '-p', first), 'the name of that process')
    if name_why:
        return f'pid {first}', name_why
    return f'{name} (pid {first})', ''


def unit_running(pid: str) -> tuple[str, str]:
    """The systemd unit a pid belongs to, user manager first.

    Read from the cgroup rather than asked of systemd: `/proc/<pid>/cgroup` names
    the unit for both managers without needing to know which one owns it, and it
    cannot prompt, stall on a bus, or exist on a machine that has no systemd at
    all — macOS reaches this function through exactly the same path.
    """
    cgroup = Path(f'/proc/{pid}/cgroup')
    if not cgroup.is_file():
        return '', f'the unit behind pid {pid}: no {cgroup} on this system'
    try:
        text = cgroup.read_text()
    except OSError as unreadable:
        return '', f'the unit behind pid {pid}: {type(unreadable).__name__}'
    for part in reversed(text.replace('/', ' ').split()):
        if part.endswith(('.service', '.scope')):
            return part, ''
    return '', ''


def package_owning(path: Path, manager: PackageManager) -> tuple[str, str]:
    """The package a file belongs to, asked of the manager this machine declares.

    Per manager rather than by trying each: the coordinate is already resolved, so
    guessing would only make a wrong answer possible on a machine that has two
    installed.

    Winget carries no query, because it has none to carry: it lists what it
    installed and never what a file belongs to. That is the module's second rule
    rather than a gap — a probe that cannot answer says so, and the row reports
    what could not be checked instead of an owner nobody measured. Written out as
    an empty entry rather than left to a `.get` default, so a manager added later
    cannot fall through here unnoticed.

    brew is read off the link rather than asked, for `syspkg.cellar_formula`'s
    reason.
    """
    if manager is PackageManager.BREW:
        return syspkg.cellar_formula(str(path)), ''
    queries: dict[PackageManager, tuple[str, ...]] = {
        PackageManager.PACMAN: ('pacman', '-Qoq', str(path)),
        PackageManager.APT: ('dpkg', '-S', str(path)),
        PackageManager.WINGET: (),
    }
    query = queries[manager]
    if not query:
        return '', f'{manager} cannot be asked which package a file belongs to'
    # Every one of these reports 'no package owns this' as exit 1, which is an
    # answer rather than a broken probe.
    answered, why = ask(query, f'which package owns {path}', absent_when=(1,))
    if why or not answered:
        return '', why
    first = answered.splitlines()[0].strip()
    # dpkg answers `package: /path`; the others answer the name alone.
    owner = first.split(':')[0].strip() if manager is PackageManager.APT else first
    return owner, ''


def removal_command(package: str, manager: PackageManager) -> str:
    """The command that removes a package, for this machine's manager.

    Generated rather than written down, because the advice is read on every
    platform this repo installs and a hardcoded `pacman` line is wrong on all but
    one of them. Winget takes no `sudo` and needs none: it asks Windows for
    elevation itself when the package requires it.
    """
    return {
        PackageManager.PACMAN: f'sudo pacman -Rs {package}',
        PackageManager.APT: f'sudo apt-get remove {package}',
        PackageManager.BREW: f'brew uninstall {package}',
        PackageManager.WINGET: f'winget uninstall {package}',
    }[manager]


@dc.dataclass(frozen=True, slots=True)
class Removal:
    """What installed a binary, and the one command that takes it away.

    `mechanism` is empty where nothing claims the file, which is a real answer
    rather than a failed probe: a binary somebody copied into `/usr/local/bin`
    has no manager to name and `rm` is what removes it.
    """

    mechanism: str
    command: str
    package: str = ''
    """The package the command removes, or '' where the command is an `rm`."""

    path: str = dc.field(default='', compare=False)
    """The copy of the binary this removes. Outside equality, because it is what
    the rest was decided from rather than part of the answer."""

    @property
    def origin(self) -> str:
        """How the row says where this copy came from."""
        return f'installed by {self.mechanism}' if self.mechanism else 'not managed by any package manager'


def language_bin_dirs(home: Path) -> tuple[tuple[Path, str], ...]:
    """The per-language bin directories, each with the name of what fills it.

    A function taking `home` rather than a module constant, for the reason
    `gotool.gobin` records: read at import, `Path.home()` freezes the real home
    into every test in the process.

    Order matters only in that no directory here is a parent of another, so the
    first match is the only match.
    """
    return (
        (home / toolchain.GO_BIN, 'go'),
        (home / toolchain.CARGO_BIN, 'cargo'),
        (home / npm.PREFIX / 'bin', 'npm'),
        (home / providers.BIN_DIR, 'uv'),
    )


def cargo_package_providing(binary: str) -> str:
    """The crate that installed a binary, from `cargo install --list`.

    Asked rather than assumed, because a crate's name and its binary's name
    differ more often than they match — `fd-find` ships `fd`, `ripgrep` ships
    `rg`, `git-delta` ships `delta`. `cargo uninstall fd` fails, so guessing the
    crate from the binary would print a command that does not work.

    The listing is a crate header at column zero and its binaries indented under
    it, so the last header seen above an indented match is the answer.
    """
    answered, why = ask(('cargo', 'install', '--list'), f'which crate installed {binary}')
    if why or not answered:
        return ''
    crate = ''
    for line in answered.splitlines():
        if not line.startswith((' ', '\t')):
            crate = line.split()[0] if line.split() else ''
        elif line.strip() == binary:
            return crate
    return ''


def uv_tool_providing(binary: str) -> str:
    """The uv tool that installed a binary, from `uv tool list`.

    `~/.local/bin` is the one directory here with more than one filler — uv
    tools, release binaries and hand-placed copies all land in it — so the
    mechanism cannot be read off the path alone. Asking uv separates them: a name
    it claims is a uv tool, and anything else is a file.
    """
    answered, why = ask(('uv', 'tool', 'list'), f'which uv tool installed {binary}')
    if why or not answered:
        return ''
    tool = ''
    for line in answered.splitlines():
        if not line.startswith(('-', ' ', '\t')):
            tool = line.split()[0] if line.split() else ''
        elif line.strip().lstrip('- ') == binary:
            return tool
    return ''


def npm_package_providing(path: Path) -> str:
    """The npm package behind a global binary, read off the symlink it is.

    A filesystem read rather than a probe, because npm has no query from binary
    to package and the answer is already on disk: every global bin entry is a
    symlink into `lib/node_modules/<package>`, and a scoped package keeps both
    segments. `npm ls -g` would name the package and never say which binary came
    from it, which is the half that is actually being asked.
    """
    try:
        resolved = path.resolve()
    except OSError:
        return ''
    parts = resolved.parts
    if 'node_modules' not in parts:
        return ''
    after = parts[parts.index('node_modules') + 1 :]
    if not after:
        return ''
    return '/'.join(after[:2]) if after[0].startswith('@') and len(after) > 1 else after[0]


def removal_of(path: Path, manager: PackageManager, home: Path) -> Removal:
    """How to remove one copy of a binary, decided by where that copy sits.

    The location is the evidence. A file in `~/go/bin` was put there by `go
    install` whatever the OS manager says, and asking brew about it answers "no
    package owns this" — true, and useless to someone holding the file.

    `rm` is the honest answer wherever a mechanism has no uninstaller of its own,
    and `go install` is the case: it writes a binary and keeps no receipt, so
    there is nothing to ask and nothing to run. Naming `rm` beats naming a
    command that does not exist, and beats saying nothing.
    """
    shown = paths.under_home(path, home)
    for directory, mechanism in language_bin_dirs(home):
        if path.parent != directory:
            continue
        if mechanism == 'cargo' and (crate := cargo_package_providing(path.name)):
            return Removal('cargo', f'cargo uninstall {crate}', crate, path=str(path))
        if mechanism == 'npm' and (package := npm_package_providing(path)):
            return Removal('npm', f'npm uninstall -g {package}', package, path=str(path))
        if mechanism == 'uv' and (tool := uv_tool_providing(path.name)):
            return Removal('uv', f'uv tool uninstall {tool}', tool, path=str(path))
        # go keeps no receipt, so its directory is the only evidence there is,
        # and a `go:` supersedes row names the binary. The other managers were
        # asked and did not claim the file, and
        # `~/.local/bin` holds release binaries and vendor installs beside the uv
        # tools, so naming that manager would name the one thing known not to
        # have put it there.
        if mechanism == 'go':
            return Removal('go', f'rm {shown}', path.name, path=str(path))
        return Removal('', f'rm {shown}', path=str(path))

    owner, _ = package_owning(path, manager)
    if owner:
        return Removal(str(manager), removal_command(owner, manager), owner, path=str(path))
    return Removal('', f'rm {shown}', path=str(path))


QUOTED_PATH = re.compile(r"'([^']+)'|\"([^\"]+)\"")
"""The path an OSError puts in its string. `strerror: 'path'` is what
`shutil`, `open` and `os.replace` all produce, so one reader covers every
provider that writes a file."""


def path_in(message: str) -> Path | None:
    """The first quoted absolute path in a message, which is the subject of it."""
    for found in QUOTED_PATH.finditer(message):
        candidate = found.group(1) or found.group(2)
        if candidate.startswith('/'):
            return Path(candidate)
    return None


def busy(path: Path) -> Diagnosis:
    """ETXTBSY: the kernel refused to write a file that is being executed.

    Worth keeping even though `file_placement.install` made this impossible for a
    release binary, because it is the shape every other writer can still hit and
    the message alone is unreadable — `[Errno 26]` names a condition rather than
    a cause.
    """
    holder, why = process_holding(path)
    unavailable = (why,) if why else ()
    if not holder:
        return Diagnosis(cause=f'{path} was being executed, so it could not be written', unavailable=unavailable)

    pid = holder.rsplit('pid ', 1)[-1].rstrip(')')
    unit, unit_why = unit_running(pid)
    if unit_why:
        unavailable = (*unavailable, unit_why)
    if unit.endswith('.service'):
        return Diagnosis(
            cause=f'{path} is being executed by {holder}, under {unit}',
            fix=f'systemctl --user stop {unit}  # then apply again',
            unavailable=unavailable,
        )
    if unit:
        # A `.scope` is a transient cgroup around something a session started —
        # a tmux pane, a login shell's child — not a unit anybody manages.
        # `systemctl stop` on one kills the pane it names, so the scope is worth
        # reporting and worth never suggesting as the thing to stop.
        return Diagnosis(
            cause=f'{path} is being executed by {holder}, started under {unit} rather than by a service',
            fix=f'kill {pid}  # then apply again',
            unavailable=unavailable,
        )
    return Diagnosis(cause=f'{path} is being executed by {holder}', fix=f'kill {pid}  # then apply again', unavailable=unavailable)


def permission(path: Path) -> Diagnosis:
    """EACCES: the path exists and this user may not write it."""
    owner, why = ask(('stat', '-c', '%U:%G %a', str(path)), f'who owns {path}')
    if why:
        return Diagnosis(cause=f'{path} could not be written by this user', unavailable=(why,))
    return Diagnosis(cause=f'{path} is owned {owner} and this user may not write it')


def no_space(path: Path) -> Diagnosis:
    """ENOSPC: the filesystem is full, and which one is the useful half.

    **`df` answering something this cannot read is a probe that could not answer,
    so it says so.** The fallback cause is word for word the sentence the
    unavailable-`df` branch prints, and an empty `unavailable` beside that sentence
    claims the mount point was measured and left out. A `--output` no
    implementation supports, an unmounted path, and a busybox `df` that ignores the
    flag all reach this branch.
    """
    about = f'which filesystem holds {path}'
    where, why = ask(('df', '-h', '--output=target,avail', str(path)), about)
    if why:
        return Diagnosis(cause=f'the filesystem holding {path} is full', unavailable=(why,))
    tail = where.splitlines()[-1].split() if where.splitlines() else []
    if len(tail) == 2:
        return Diagnosis(cause=f'{tail[0]} is full ({tail[1]} available), so {path.name} could not be written')
    return Diagnosis(
        cause=f'the filesystem holding {path} is full',
        unavailable=(f'{about}: df answered {where.strip()!r}, which is not a mount point and a size',),
    )


CURL_CAUSES = {
    6: 'the host name would not resolve',
    7: 'the connection was refused or filtered before any reply',
    22: 'the server answered with an HTTP error',
    28: 'the request timed out',
    35: 'the TLS handshake failed',
    51: "the server's certificate or fingerprint was rejected",
    56: 'the connection was reset while receiving',
    60: 'the TLS certificate is not signed by a CA this machine trusts',
    77: 'the CA certificate bundle could not be read',
}
"""What curl's exit status means, for the codes this fleet actually sees.

Named because a bare number is where a diagnosis stops. `install script exited 60`
is the whole of what a TLS-intercepted machine gets told, and 60 is curl's code
for a certificate it will not verify — one CA import away from fixed, and it reads
as an outage.

Only curl's, and only where a caller knows the number came from curl. A vendor
install script running under `set -e` exits with its own status, so four of the five
custom installers report 1 for the same block — which is why the transcript matters
more than the code, and why nothing here guesses from a number alone.
"""

INTERCEPTED = (
    'certificate verify failed',
    'unable to get local issuer certificate',
    'self signed certificate',
    'self-signed certificate',
    'SSLCertVerificationError',
    'CERTIFICATE_VERIFY_FAILED',
)
"""Text that means the transport rejected a certificate rather than failing to connect.

Matched on the message because that is what every layer here actually has: httpx2
raises `ConnectError` wrapping an ssl error whose `str()` carries this, curl prints
it, and git prints it. The distinction is the whole diagnosis — a refused connection
needs an offline bundle and an untrusted certificate needs a CA, and reporting the
second as the first is what sends somebody to build a tarball for a two-minute fix.
"""


TRUST_STORES = {
    '/usr/local/share/ca-certificates': 'sudo update-ca-certificates',
    '/etc/ca-certificates/trust-source/anchors': 'sudo trust extract-compat',
    '/etc/pki/ca-trust/source/anchors': 'sudo update-ca-trust',
}
"""Where a machine takes an extra CA, and the command that rebuilds its bundle.

One mapping rather than a tuple of paths beside a dict of commands. Two structures
that have to stay in lockstep drift, and the drift lands inside the error path: the
lookup for the refresh command ran while composing a diagnosis, so a store added to
one and not the other raised `KeyError` in the middle of explaining a failure.

Probed for existence rather than selected from the package-manager coordinate: a
container and a WSL distribution can disagree with the coordinate their profile
declares, and the directory being there is the fact that matters. Ordered
most-specific first, and dicts keep insertion order.

**No macOS entry, and its absence is the answer rather than a gap.** The trust store
there is the Keychain, reached through `security add-trusted-cert` against a
keychain path this cannot know — so a Mac takes the branch that names no fix and
says why, which is honest, where naming a directory it does not have would send a
reader to conclude the certificate was not the problem.
"""

INTERCEPTED_CAUSE = 'the TLS certificate presented is not signed by a CA this machine trusts, which is what a corporate proxy does'
"""What an intercepted connection is, written once.

Read by `network.py` as well, which reports the same condition about a probe. It was
written out at both, and the closing hint in `network check` then tested one against
the other with a substring — so rewording either sentence silently stopped the hint
firing, with nothing asserting it.
"""


def intercepted(stores: dict[str, str] | None = None) -> Diagnosis:
    """A certificate this machine will not trust, and where its trust store is.

    The extra CA path is asked of the machine rather than written down, because the
    answer differs per distribution and a wrong path is worse than none: a reader
    told to drop a file somewhere Debian does not look will conclude the CA was not
    the problem.

    `stores` is a parameter so both branches are reachable from a test. The
    no-store branch is not a rare one — it is what macOS takes, since none of
    these directories exists there — and a test that could only run on the machine
    it happened to be written on asserted nothing about it.
    """
    known = TRUST_STORES if stores is None else stores
    found = [candidate for candidate in known if Path(candidate).is_dir()]
    if not found:
        return Diagnosis(
            cause=INTERCEPTED_CAUSE,
            unavailable=('where to install a CA: no known trust-store directory on this machine',),
        )
    return Diagnosis(cause=INTERCEPTED_CAUSE, fix=f'install the proxy CA into {found[0]}, then: {known[found[0]]}')


WRITE_FAILURES = (
    ('Text file busy', busy),
    ('Permission denied', permission),
    ('No space left', no_space),
)
"""What a message has to contain for a probe to be worth running.

Matched on the strerror text rather than on an errno number, because these
arrive as the `str()` of an exception a provider caught, and the number is not
always in it. Ordered, and the first match wins.
"""


def cause_line(lines: Iterable[str]) -> str:
    """The first line carrying text `explain` can read a cause from, or ''.

    Here rather than in the caller because the markers are this module's, and a
    provider deciding which of its own output is worth keeping has to ask the same
    question `explain` will ask later. Reaching into `INTERCEPTED` from outside put
    that answer in two places, and the copy is the one that goes stale when a
    marker is added.

    Only interception, because it is the one cause a marker alone establishes. The
    `WRITE_FAILURES` markers need a path out of the message and a probe against the
    filesystem, so a line matching one is a candidate rather than a cause.
    """
    return next((line for line in lines if any(marker in line for marker in INTERCEPTED)), '')


def explain(item: str, message: str) -> str:
    """A provider's failure message, plus what the machine says about it.

    Returns the message unchanged when nothing here recognizes it. That is the
    common case and it must stay cheap: no probe runs until a known failure is
    matched *and* a path was found to ask about, so an unrecognized failure costs
    one regex.

    `item` is the address, whose first segment names the provider — which is what
    makes this granular rather than one table for everything. Today every entry
    is a file-write failure and so applies to any provider that writes one; a
    provider needing its own reading adds a branch here rather than a new call
    site.

    **The interception test comes first, and runs no probe.** It reads two paths off
    the filesystem and matches text, where the write branches shell out — so putting
    it ahead costs nothing and stops a certificate rejection being read as one of
    them. It matters that it is reachable at all: every download failure arrived here
    as `could not download <url>` until `github_release.download_asset` began
    carrying its exception, so this table's two filesystem markers were unreachable
    from a download and this one had nothing to match on.
    """
    if any(marker in message for marker in INTERCEPTED):
        found = intercepted()
        return '\n'.join((message, *found.lines())) if found else message

    for marker, interpret in WRITE_FAILURES:
        if marker not in message:
            continue
        path = path_in(message)
        if path is None:
            return message
        found = interpret(path)
        return '\n'.join((message, *found.lines())) if found else message
    return message


def curl_cause(returncode: int) -> str:
    """What a curl exit status means, or '' for one nothing here names.

    Public because two callers want it and neither should keep its own copy: the
    connectivity probe runs curl directly, and a provider reporting a vendor script's
    status has a number that may or may not be curl's. Empty rather than a guess for
    an unknown code, since inventing a cause is what makes a diagnosis untrustworthy.
    """
    return CURL_CAUSES.get(returncode, '')
