"""The six axes a machine actually varies along, and the labels that bundle them.

A machine reaches its point either way: through a `PLATFORM_BUNDLES` label, or by
naming its six coordinates directly in the manifest. The labels are not a roster
of the fleet — they are the shorthands that happen to have earned a name.


`PLATFORM` is not an axis. It is a *fused point* — package manager, OS family,
display stack, host and capacity collapsed into one string — which is why
Arch-on-WSL is inexpressible: it needs pacman from `archlinux` and the WSL host
from `wsl`, and no single string carries both. A Ubuntu desktop is the same
problem from the other side, costing a third apt installer and 19 duplicated
Wayland files despite every one of its coordinates already existing.

The label survives the split. `archlinux` stays a legal thing for a manifest to
declare and means exactly one row of `PLATFORM_BUNDLES` — Bazel's correction,
which kept the platform name as a convenience bundle over the constraint tuple.
What changes is that code asking *one* coordinate stops having to ask for the
whole point.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import os
import platform
import shutil
from pathlib import Path


class PackageManager(enum.StrEnum):
    APT = 'apt'
    PACMAN = 'pacman'
    BREW = 'brew'
    WINGET = 'winget'


class OSFamily(enum.StrEnum):
    DARWIN = 'darwin'
    LINUX = 'linux'
    WINDOWS = 'windows'


class DisplayStack(enum.StrEnum):
    AQUA = 'aqua'
    WAYLAND = 'wayland'
    NONE = 'none'


class Host(enum.StrEnum):
    NATIVE = 'native'
    WSL = 'wsl'


class Virtualization(enum.StrEnum):
    """Whether the OS runs inside another, in `systemd-detect-virt`'s words: a profile's name for the `host` axis."""

    NONE = 'none'
    WSL = 'wsl'


HOST_OF_VIRTUALIZATION = {Virtualization.NONE: Host.NATIVE, Virtualization.WSL: Host.WSL}

VIRTUALIZATION_OF_HOST = {host: virtualization for virtualization, host in HOST_OF_VIRTUALIZATION.items()}


class NetworkTrust(enum.StrEnum):
    FLEET = 'fleet'
    NONFLEET = 'nonfleet'


class Capacity(enum.StrEnum):
    WORKSTATION = 'workstation'
    SERVER = 'server'


INSTALLER_FAMILIES: dict[PackageManager, tuple[str, ...]] = {
    PackageManager.APT: ('apt',),
    PackageManager.PACMAN: ('pacman', 'aur'),
    PackageManager.BREW: ('brew', 'cask', 'mas'),
    PackageManager.WINGET: ('winget',),
}
"""A package manager selects a *family* of installers, not one.

Reading `pacman` as a single installer drops the five `aur:` entries from
archlinux-personal; reading `brew` as one drops all 21 casks and 12 Mac App Store
apps from macos-personal. Both machines would install and neither would say
anything was missing.

A family of one is still written out, `apt` and `winget` alike.
`Coordinates.installers` is a total lookup and `registry.by_manager` performs it
on every system change, so a manager with no row here raises `KeyError` the first
time a machine declares it — a crash where the missing thing is a table entry
nobody can see from the traceback.
"""


@dc.dataclass(frozen=True, slots=True)
class Coordinates:
    package_manager: PackageManager
    os_family: OSFamily
    display_stack: DisplayStack
    host: Host
    network_trust: NetworkTrust
    capacity: Capacity

    @property
    def installers(self) -> tuple[str, ...]:
        return INSTALLER_FAMILIES[self.package_manager]

    @property
    def directories(self) -> tuple[str, ...]:
        """The `<axis>/<value>` directories this machine selects, in axis order.

        One per axis, always — a machine is at exactly one point on each. Which
        of them exist on disk is a separate question, and most do not: an axis
        earns a directory only when something differs along it.

        Named for what it is rather than for what a tree does with it, because
        the three trees do different things. `shell/` **layers** them: every one
        that exists is sourced, additively. `configs/` and `apps/` hold
        **variants**: one file wins and nothing merges. The same tuple feeds
        both, so it can be neither word.
        """
        return tuple(f'{directory}/{getattr(self, axis)}' for axis, directory in AXIS_DIRS.items())

    def as_dict(self) -> dict[str, str]:
        return {field.name: str(getattr(self, field.name)) for field in dc.fields(self)}


def incoherent(point: Coordinates) -> tuple[str, ...]:
    """Combinations no machine can be, each with the reason it cannot.

    Six independent axes is what makes a fifth machine cheap; it is also what
    lets a manifest name a point that does not exist. `platform:` could not — it
    was four hand-written tuples — so nothing has ever had to check this, and a
    manifest declaring `coordinates:` directly is new surface.

    Deliberately only the combinations that are *impossible*, not the ones that
    are merely unused. Homebrew on Linux is a real thing nobody here runs, and
    forbidding it would be inventing a constraint rather than recording one.
    Winget off Windows is the asymmetric case and is forbidden rather than
    merely unused, because there is no such client to run — and every other rule
    keys on `os_family`, so it would otherwise be the one manager no rule ever
    looks at.

    Independent `if`s rather than a chain, which is not a style choice. The aqua
    rule was the `elif` of the darwin branch, so a second OS family written as
    another `elif` would have shadowed it and let windows-on-aqua through. That
    hole widens with every family added, and it shows up in no diff.
    """
    problems = []
    if point.os_family is OSFamily.DARWIN:
        if point.package_manager is not PackageManager.BREW:
            problems.append(f'{point.package_manager} is not a macOS package manager')
        if point.host is Host.WSL:
            problems.append('wsl hosts Linux; there is no macOS inside it')
        if point.display_stack is DisplayStack.WAYLAND:
            problems.append('wayland is a Linux display stack; macOS draws on aqua')
    if point.os_family is OSFamily.WINDOWS:
        if point.package_manager is not PackageManager.WINGET:
            problems.append(f'{point.package_manager} is a Unix package manager')
        if point.host is Host.WSL:
            problems.append('wsl hosts Linux, and Windows is what it runs inside')
        if point.display_stack is DisplayStack.WAYLAND:
            problems.append('wayland is a Linux display stack; Windows draws through the Desktop Window Manager')
    if point.package_manager is PackageManager.WINGET and point.os_family is not OSFamily.WINDOWS:
        problems.append('winget is a Windows Store client')
    if point.display_stack is DisplayStack.AQUA and point.os_family is not OSFamily.DARWIN:
        problems.append('aqua is the macOS display stack')
    return tuple(problems)


PLATFORM_BUNDLES: dict[str, Coordinates] = {
    'macos': Coordinates(PackageManager.BREW, OSFamily.DARWIN, DisplayStack.AQUA, Host.NATIVE, NetworkTrust.FLEET, Capacity.WORKSTATION),
    'archlinux': Coordinates(
        PackageManager.PACMAN, OSFamily.LINUX, DisplayStack.WAYLAND, Host.NATIVE, NetworkTrust.FLEET, Capacity.WORKSTATION
    ),
    'wsl': Coordinates(PackageManager.APT, OSFamily.LINUX, DisplayStack.NONE, Host.WSL, NetworkTrust.NONFLEET, Capacity.WORKSTATION),
    'linux': Coordinates(PackageManager.APT, OSFamily.LINUX, DisplayStack.NONE, Host.NATIVE, NetworkTrust.FLEET, Capacity.SERVER),
}
"""The four platform strings, written out as the tuples they always were.

A manifest resolves through this table or declares `coordinates:` directly —
never both, because two spellings of the same fact is the drift this exists to
end.
"""


def platform_label(declared: Coordinates) -> str:
    """Which label these coordinates carry.

    Keyed on the package manager, with apt split by host, which is the whole of
    what the labels distinguish. It selects nothing that deploys: a label is
    printed in a run's header and matched by a `platform:` narrowing.

    The only answer to the question, and `Machine.platform_label` reads it here
    rather than storing one — a stored label is whatever the manifest spelled, and
    a manifest declaring `coordinates:` spells nothing. Deriving also answers where
    no single label exists to store: Arch-on-WSL lands on the pacman answer,
    because the tuple carries both facts while a fused string has no row for the
    combination.

    Winget is answered explicitly rather than left to the last line, which is a
    fallthrough and not a Linux test — it labels everything that is neither brew
    nor pacman. A Windows machine reaching it would print `linux` in every run
    header and match a `platform: linux` narrowing, which is the failure mode of
    a default that reads as an answer.
    """
    if declared.package_manager is PackageManager.BREW:
        return 'macos'
    if declared.package_manager is PackageManager.PACMAN:
        return 'archlinux'
    if declared.package_manager is PackageManager.WINGET:
        return 'windows'
    return 'wsl' if declared.host is Host.WSL else 'linux'


AXIS_TYPES: dict[str, type[enum.StrEnum]] = {
    'package_manager': PackageManager,
    'os_family': OSFamily,
    'display_stack': DisplayStack,
    'host': Host,
    'network_trust': NetworkTrust,
    'capacity': Capacity,
}
"""Named rather than read off `Coordinates.__annotations__`, which
`from __future__ import annotations` leaves as strings to be resolved by name."""

AXES = tuple(AXIS_TYPES)

AXIS_DIRS: dict[str, str] = {
    'package_manager': 'pkg',
    'os_family': 'os',
    'display_stack': 'display',
    'host': 'host',
    'network_trust': 'trust',
    'capacity': 'capacity',
}
"""What each axis is called when it names a directory in `configs/`, `shell/`
and `apps/`.

Short rather than the field name, because these appear in every deployed path
and `package_manager/pacman/.config/…` reads worse than `pkg/pacman/…` for no
extra information. The mapping is a design constant — six axes, fixed — so it is
written once here and read everywhere else.
"""


def directory_names() -> frozenset[str]:
    """Every `<axis>/<value>` directory a tree may legally contain.

    The tree validator's whole vocabulary: anything under `configs/`, `shell/` or
    `apps/` that is neither `common` nor one of these is a typo that would
    otherwise deploy to nobody and say nothing.
    """
    names: set[str] = set()
    for axis, directory in AXIS_DIRS.items():
        names.update(f'{directory}/{value}' for value in AXIS_TYPES[axis])
    return frozenset(names)


class Arch(enum.StrEnum):
    """The CPU, which is measured and never declared.

    Deliberately **not** a seventh entry in `Coordinates`. That tuple is what a
    manifest says a machine is, and no manifest says what processor it runs on —
    the CPU is a fact about the box, in the same family as `Detected` below.
    Release assets are the only thing that needs it, and they need it paired with
    the OS, which is what `Target` is.
    """

    X86_64 = 'x86_64'
    ARM64 = 'arm64'


@dc.dataclass(frozen=True, slots=True)
class Target:
    """What a release asset is named for: an OS and a CPU, together.

    Together because neither answers alone. macOS is the one platform serving two
    architectures, so a tool spelling only one of them is invisible from whichever
    Mac happens to run a check — which is the exact fusion `PLATFORM` hid.
    """

    os_family: OSFamily
    arch: Arch

    @property
    def is_darwin(self) -> bool:
        return self.os_family is OSFamily.DARWIN

    @property
    def is_arm(self) -> bool:
        return self.arch is Arch.ARM64


def target_for(declared: Coordinates) -> Target:
    """What this machine's release assets are named for.

    The OS is taken from the manifest and the CPU is measured, which is the split
    the two halves are: a fresh machine has no `~/.env` to read its platform from
    and detecting it instead is how a wsl manifest once deployed the linux shell
    layer for a whole install — while no manifest anywhere says what processor
    a box has.
    """
    return Target(declared.os_family, detect_arch())


def detect_arch(machine: str | None = None) -> Arch:
    """`uname -m`, reduced to the two the fleet runs.

    Anything unrecognized answers x86_64 rather than raising: two architectures
    is the whole spread here, and a release installer that refused to guess would
    refuse to run at all on a box nobody has yet.
    """
    name = (machine or platform.machine()).lower()
    return Arch.ARM64 if name in {'arm64', 'aarch64'} else Arch.X86_64


@dc.dataclass(frozen=True, slots=True)
class Detected:
    """The three coordinates the box can answer about itself.

    Declare what cannot be detected, detect the rest. `display_stack` is knowable
    only at runtime — `$WAYLAND_DISPLAY` exists after an install, not during one —
    and `capacity` and `network_trust` are intentions that nothing on the machine
    knows.
    """

    os_family: OSFamily
    package_manager: PackageManager | None
    host: Host


def detect(root: Path = Path('/')) -> Detected:
    """Measure what this machine can say about itself.

    `root` exists for the tests: every probe is a file or a binary, so pointing
    them at a fixture is the whole seam and nothing in this module is patched.
    """
    family = os_family()
    return Detected(os_family=family, package_manager=package_manager(family), host=host(root))


def os_family() -> OSFamily:
    """Which OS this interpreter is running on, by the name its build reports.

    `Windows` is the live answer, and the rest is a guard rather than a branch
    anyone reaches. `platform.system()` reports the kernel an interpreter was
    built against, and the interpreter here is whatever `uv` resolved — which on
    that machine is a python-build-standalone CPython, a native Windows binary
    that answers `Windows` whichever shell invoked it. Git for Windows ships no
    Python of its own, so nothing about running under Git Bash changes this.

    The emulation spellings are what a Python installed *inside* MSYS2 by its own
    pacman would answer: `MSYS_NT-10.0-26100`, `MINGW64_NT-…` from the subsystem
    Git Bash is built on, `CYGWIN_NT-…` from the ancestor of both. Nothing in this
    fleet installs one, and matching them costs a prefix test.

    Reading only `Windows` is the failure worth naming, because the fallthrough is
    Linux rather than unknown: `disagreements` would tell such a machine that its
    manifest declares windows while the machine is linux, on every run, and the
    advice would be to fix the manifest.
    """
    system = platform.system()
    if system == 'Darwin':
        return OSFamily.DARWIN
    if system == 'Windows' or system.lower().startswith(('msys_nt', 'mingw', 'cygwin')):
        return OSFamily.WINDOWS
    return OSFamily.LINUX


def package_manager(family: OSFamily) -> PackageManager | None:
    """The manager on PATH, asked of the family rather than tried in turn.

    Winget is looked up under both spellings because `shutil.which` consults
    `PATHEXT` only where `os.name` is `nt`, which an MSYS2 interpreter is not —
    it would search for an extensionless `winget` that Windows does not ship, and
    report a machine with winget installed as having no package manager at all.
    """
    if family is OSFamily.DARWIN:
        return PackageManager.BREW if shutil.which('brew') else None
    if family is OSFamily.WINDOWS:
        return PackageManager.WINGET if shutil.which('winget') or shutil.which('winget.exe') else None
    for manager in (PackageManager.PACMAN, PackageManager.APT):
        if shutil.which(str(manager)):
            return manager
    return None


def host(root: Path) -> Host:
    """WSL, by the two signals that survive a container and a systemd unit.

    `$WSL_DISTRO_NAME` is absent under any process WSL did not start, which is
    why `/proc/version` is read as well rather than instead.
    """
    if os.environ.get('WSL_DISTRO_NAME'):
        return Host.WSL
    version = root / 'proc' / 'version'
    if version.is_file() and 'microsoft' in version.read_text().lower():
        return Host.WSL
    return Host.NATIVE


def disagreements(declared: Coordinates, detected: Detected) -> list[str]:
    """Where the manifest and the machine disagree on something measurable.

    The declaration always wins — a fresh machine has no `~/.env` and detecting
    the platform instead is how a wsl manifest once deployed the linux shell
    layer for a whole install. But a mismatch is worth *reporting*, which
    nothing does today: a manifest saying pacman on an apt box currently installs
    nothing and says nothing.
    """
    found = []
    if declared.os_family is not detected.os_family:
        found.append(f'manifest declares {declared.os_family}, this machine is {detected.os_family}')
    if detected.package_manager is not None and declared.package_manager is not detected.package_manager:
        found.append(f'manifest declares {declared.package_manager}, this machine has {detected.package_manager}')
    if declared.host is not detected.host:
        found.append(f'manifest declares host {declared.host}, this machine is {detected.host}')
    return found
