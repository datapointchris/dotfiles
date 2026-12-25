"""What `packages.yml` declares, for the leaves that browse it.

`listed`, `shown`, `matching` and `counted` each answer one question with values, and
`commands/render_declared_packages.py` words them. A name or a section nothing declares
raises a `Refusal`.

Each reads the raw YAML rather than `catalog.load`, so a `packages.yml` that will not
load can still be listed while it is being fixed. `catalog.py` holds what a section may
say, and `validate.py` asks whether this file says it.
"""

import dataclasses as dc
import platform
import shutil
from collections import Counter
from collections.abc import Sequence
from enum import Enum
from pathlib import Path
from typing import Any

from dotfiles import catalog
from dotfiles import paths
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.coordinates import detect_arch
from dotfiles.providers import custom
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

SECTION_STRUCTURES = {section: cls.structure for section, cls in catalog.SECTIONS.items()}
"""How each section is spelled, for the raw-dict walks below. `catalog.SECTIONS`
is the one description of that; nothing here restates it."""

PACKAGE_SECTIONS = tuple(catalog.SECTIONS)


class InstallStatus(Enum):
    """Package installation status."""

    INSTALLED = 'installed'
    APP_ONLY = 'app-only'
    NOT_INSTALLED = 'not-installed'
    NOT_AVAILABLE = 'not-available'


class Platform(Enum):
    """Supported platforms."""

    MACOS = 'macos'
    ARCH = 'archlinux'
    LINUX = 'linux'
    UNKNOWN = 'unknown'


def get_packages_file() -> Path:
    """The declaration this checkout carries, or a refusal naming its absence.

    `paths` is the one module that resolves the checkout, and `$DOTFILES_DIR` is
    the knob it reads.
    """
    if paths.packages_file().exists():
        return paths.packages_file()

    raise Refusal('packages.yml not found')


def load_packages() -> dict[str, Any]:
    """Load and parse packages.yml."""
    return catalog.parse_yaml(get_packages_file().read_text())


def get_all_packages(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Get all packages with their section attached as section, and a named index's URL as index_url."""
    indexes, _ = catalog.uv_indexes(data.get(catalog.UV_INDEXES))
    all_packages = []
    for section in PACKAGE_SECTIONS:
        for pkg in iter_section_entries(data, section):
            if isinstance(pkg, dict) and 'name' in pkg:
                pkg_copy = dict(pkg)
                pkg_copy['section'] = section
                if pkg.get('index') in indexes:
                    pkg_copy['index_url'] = indexes[pkg['index']]
                all_packages.append(pkg_copy)
    return all_packages


ARCH_MARKER = Path('/etc/arch-release')
"""What splits Linux into Arch and everything else, and then pacman from apt."""


def platform_of(system: str, arch_marker: Path) -> Platform:
    """The platform that `platform.system()` and Arch's marker file name between them."""
    if system == 'Darwin':
        return Platform.MACOS
    if system == 'Linux':
        return Platform.ARCH if arch_marker.exists() else Platform.LINUX
    return Platform.UNKNOWN


def get_current_platform() -> Platform:
    """The platform of the machine this runs on."""
    return platform_of(platform.system(), ARCH_MARKER)


def is_available_on_platform(pkg: dict[str, Any], current: Platform) -> bool:
    """Whether a machine on the `current` platform can install this package."""
    section = pkg.get('section', '')

    # Platform-exclusive sections
    macos_only = ('macos_casks', 'mas_apps')
    linux_only = ('flatpak_apps',)

    if section in macos_only and current != Platform.MACOS:
        return False
    if section in linux_only and current == Platform.MACOS:
        return False

    # System packages must have an entry for the current package manager
    if section == 'system_packages':
        if current == Platform.MACOS:
            return 'brew' in pkg or 'port' in pkg
        if current == Platform.ARCH:
            return 'pacman' in pkg or 'aur' in pkg
        return 'apt' in pkg  # Linux/Ubuntu default

    return True


def check_installed(pkg: dict[str, Any], current: Platform) -> tuple[InstallStatus, str | None]:
    """Check if a package is installed and return its status and path."""
    if not is_available_on_platform(pkg, current):
        return InstallStatus.NOT_AVAILABLE, None

    name = pkg.get('name', '')
    cmd_name = pkg.get('command', name)
    section = pkg.get('section', '')

    # Check binary_link field (used by github_releases)
    binary_link = pkg.get('binary_link', '')
    if binary_link:
        link_path = Path(binary_link).expanduser()
        if link_path.exists():
            return InstallStatus.INSTALLED, str(link_path)

    # An explicit path, for the entries that PATH cannot answer for. A sourced bash
    # library has nothing for `which` to find, and rustup's proxy answers for
    # rust-analyzer whether or not the component is installed.
    installed_path = pkg.get('installed_path', '')
    if installed_path:
        family = OSFamily.DARWIN if current is Platform.MACOS else OSFamily.LINUX
        target = Path(custom.installed_path(installed_path, Target(family, detect_arch()))).expanduser()
        if target.exists():
            return InstallStatus.INSTALLED, str(target)
        return InstallStatus.NOT_INSTALLED, None

    # Check if command is in PATH
    which_path = shutil.which(cmd_name)
    if which_path:
        return InstallStatus.INSTALLED, which_path

    # uv installs a tool per directory, and some of them are libraries pulled in
    # for another tool's benefit (numpy for the Jupyter stack) with no console
    # script of their own.
    if section in ('uv_tools', 'git_uv_tools'):
        uv_dir = paths.uv_tool_dir() / name
        if uv_dir.is_dir():
            return InstallStatus.INSTALLED, str(uv_dir)

    # Check macOS application bundles
    if section in ('macos_casks', 'mas_apps'):
        app_path = find_macos_app(name)
        if app_path:
            return InstallStatus.APP_ONLY, str(app_path)

    return InstallStatus.NOT_INSTALLED, None


def find_macos_app(name: str) -> Path | None:
    """Find a macOS .app bundle by name (case-insensitive)."""
    target = f'{name}.app'.lower()
    for base in (Path('/Applications'), Path.home() / 'Applications'):
        if not base.exists():
            continue
        for entry in base.iterdir():
            if entry.name.lower() == target:
                return entry
    return None


def section_counts(data: dict[str, Any]) -> dict[str, int]:
    """How many entries each section declares, sections with none left out.

    Named once so a caller can ask for it instead of counting the words in a
    printed row.
    """
    counted = {section: sum(1 for _ in iter_section_entries(data, section)) for section in PACKAGE_SECTIONS}
    return {section: count for section, count in counted.items() if count}


def tag_counts(data: dict[str, Any]) -> dict[str, int]:
    """How many packages carry each tag, most-used first."""
    counted: Counter[str] = Counter()
    for pkg in get_all_packages(data):
        counted.update(pkg.get('tags', []))
    return dict(counted.most_common())


@dc.dataclass(frozen=True, slots=True)
class Counts:
    """How many packages are declared, by section and by tag."""

    sections: dict[str, int]
    tags: dict[str, int]
    total: int

    def as_dict(self) -> dict[str, Any]:
        return dc.asdict(self)


def counted() -> Counts:
    """Count the declared packages per section and per tag, with the total."""
    data = load_packages()
    sections = section_counts(data)
    return Counts(sections=sections, tags=tag_counts(data), total=sum(sections.values()))


def sections_named(sections: Sequence[str]) -> list[str]:
    """The sections a lookup was narrowed to, refusing any that is not one."""
    named = list(sections)
    unknown = [section for section in named if section not in PACKAGE_SECTIONS]
    if unknown:
        raise Refusal(
            f'unknown section {", ".join(unknown)}',
            code=ExitCode.USAGE,
            advice=f'available: {", ".join(PACKAGE_SECTIONS)}',
        )
    return named


LIST_EVERY_PACKAGE = 'dotfiles packages list'
"""The command that lists the whole declaration, as the front door accepts it."""


def scope_of(named: list[str]) -> str:
    """The ` in <sections>` a refusal adds where the lookup was narrowed."""
    return f' in {", ".join(named)}' if named else ''


def show_advice(name_lower: str, named: list[str], within: list[dict[str, Any]]) -> str:
    """What a `show` that found nothing tells the reader to try instead.

    Names containing the one typed come first. Failing that, a narrowed lookup
    prints the names it looked through, because a noun's sections hold few and
    the reader came through that noun, so a command outside it is a detour.
    Unnarrowed, the whole declaration is too long to print, so the advice is the
    command that lists it.
    """
    near = [pkg['name'] for pkg in within if name_lower in pkg.get('name', '').lower()]
    if near:
        return f'did you mean: {", ".join(near[:5])}'
    if named:
        declared = ', '.join(sorted(pkg['name'] for pkg in within)) or 'none'
        return f'declared{scope_of(named)}: {declared}'
    return f'list them with: {LIST_EVERY_PACKAGE}'


PLATFORM_FIELDS = catalog.SystemPackage.MANAGERS
METADATA_FIELDS = (
    ('package', 'Go package'),
    ('repo', 'Repository'),
    ('github_repo', 'GitHub'),
    ('index', 'Index'),
    ('index_url', 'Index URL'),
)
"""The entry keys `show` reports as metadata, and the label each is printed under.

Each label carries the key's own word, so a row read on screen is a string that
finds the entry in `packages.yml` and the field in `show --json`. `package` takes
the language as well, because the block's heading already reads `Package: <name>`
and one word over both would put two questions under one label. `index_url` is
the one key no row writes: `get_all_packages` resolves it from `uv_indexes`.
"""


@dc.dataclass(frozen=True, slots=True)
class Shown:
    """Everything `show` reports about one entry, each value as the file spells it."""

    name: str
    description: str
    section: str
    tags: list[str]
    platforms: dict[str, Any]
    metadata: dict[str, Any]
    status: InstallStatus
    path: str | None

    @property
    def available(self) -> bool:
        """Whether this platform can install it at all."""
        return self.status is not InstallStatus.NOT_AVAILABLE

    def as_dict(self) -> dict[str, Any]:
        """The `--json` document.

        `installed` is None where the package is not available on this platform.
        The rendered form says that by printing no status line, which a reader of
        the text cannot tell from a probe that found nothing.
        """
        return {
            'name': self.name,
            'description': self.description,
            'section': self.section,
            'tags': self.tags,
            'platforms': self.platforms,
            'metadata': self.metadata,
            'available': self.available,
            'installed': self.status.value if self.available else None,
            'path': self.path,
        }


def described(pkg: dict[str, Any], current: Platform) -> Shown:
    """One raw entry, measured against a machine on the `current` platform."""
    status, path = check_installed(pkg, current)
    return Shown(
        name=pkg['name'],
        description=pkg.get('description', ''),
        section=pkg['section'],
        tags=pkg.get('tags', []),
        platforms={field: pkg[field] for field in PLATFORM_FIELDS if field in pkg},
        metadata={field: pkg[field] for field, _ in METADATA_FIELDS if field in pkg},
        status=status,
        path=path,
    )


def shown(name: str, sections: Sequence[str] = (), *, current: Platform | None = None) -> list[Shown]:
    """Every entry of this name, inside whatever sections were named.

    Unnarrowed for `packages show`, which is the door onto the whole declaration.
    A noun owning part of it narrows to its own sections — `toolchains show`
    answering for a cargo package makes the address vocabulary a suggestion.

    The entries that `current` can install come first, and None asks this machine
    which platform that is. Refuses where none match.
    """
    current = current or get_current_platform()
    data = load_packages()
    named = sections_named(sections)
    within = [pkg for pkg in get_all_packages(data) if not named or pkg['section'] in named]

    name_lower = name.lower()
    matches = [described(pkg, current) for pkg in within if pkg.get('name', '').lower() == name_lower]
    if not matches:
        raise Refusal(f'no package named {name}{scope_of(named)}', code=ExitCode.USAGE, advice=show_advice(name_lower, named, within))
    return sorted(matches, key=lambda one: not one.available)


def matches_query(pkg: dict[str, Any], query_lower: str) -> bool:
    """Whether a lowercased substring appears in a package's name, description or any tag."""
    fields = (str(pkg.get('name', '')), str(pkg.get('description', '')), *(str(tag) for tag in pkg.get('tags', [])))
    return any(query_lower in field.lower() for field in fields)


def matching(query: str, *, current: Platform | None = None) -> list[Shown]:
    """Every entry whose name, description or tags hold this substring, in any case, measured as `shown` measures one."""
    current = current or get_current_platform()
    query_lower = query.lower()
    return [described(pkg, current) for pkg in get_all_packages(load_packages()) if matches_query(pkg, query_lower)]


@dc.dataclass(frozen=True, slots=True)
class Listed:
    """One row of a listing, each value as the file spells it."""

    name: str
    description: str
    section: str
    tags: list[str]

    def as_dict(self) -> dict[str, Any]:
        return dc.asdict(self)


def listed(sections: Sequence[str] = ()) -> list[Listed]:
    """Every declared entry, in the order of the sections named, or of the catalog where none is."""
    data = load_packages()
    return [
        Listed(name=pkg['name'], description=pkg.get('description', ''), section=section, tags=pkg.get('tags', []))
        for section in sections_named(sections) or PACKAGE_SECTIONS
        for pkg in iter_section_entries(data, section)
        if isinstance(pkg, dict) and 'name' in pkg
    ]


def iter_section_entries(data: dict[str, Any], section: str):
    """Yield each entry from a section, whatever shape the section is spelled in.

    A raw-dict walk, and the last one in the package: everything that decides
    anything reads `catalog.load`. What is left here is browsing — `packages
    list`, `show`, `search` — which wants the file as written rather than as
    validated, so a typo is still listable while it is being fixed.
    """
    structure = SECTION_STRUCTURES.get(section)
    section_data = data.get(section)
    if section_data is None:
        return

    if structure is catalog.Structure.LIST:
        if isinstance(section_data, list):
            yield from section_data
    elif structure is catalog.Structure.GROUPED:
        if isinstance(section_data, dict):
            for category in section_data.values():
                if isinstance(category, list):
                    yield from category
    elif structure is catalog.Structure.KEYED and isinstance(section_data, dict):
        for key, entry in section_data.items():
            if isinstance(entry, dict):
                yield {'name': key, **entry}
