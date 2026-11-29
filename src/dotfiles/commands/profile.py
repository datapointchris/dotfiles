"""This box's profile: writing it, and reading it back.

`init` writes `~/.config/dotfiles/profile.yml`, from an old manifest or from a
box's name and platform, and `show` prints what the file declares. Neither verb
resolves a tool set or a row against the catalog.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import typer
import yaml

from dotfiles import catalog
from dotfiles import paths
from dotfiles import profile
from dotfiles import profile_from_manifest
from dotfiles.output import EVIDENCE_INDENT
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import success

app = typer.Typer(
    no_args_is_help=True,
    help="This box's profile: what it is, and what it installs",
    epilog=(
        'Examples:\n\n'
        'dotfiles profile init --from-manifest install/manifests/wsl-work-workstation.yml — write it from a manifest\n\n'
        'dotfiles profile show — what the profile declares'
    ),
)

ProfileOption = typer.Option(None, '--profile', help='The profile file, in place of ~/.config/dotfiles/profile.yml')
OverlayOption = typer.Option(None, '--overlay', help='An overlay path for the profile to name, in order; repeat it for more')


@app.command(
    'show',
    epilog=(
        "Examples:\n\ndotfiles profile show — what this box declares\n\ndotfiles profile show --json — the same, in the schema's shape"
    ),
)
def show_profile(
    profile_path: Path = ProfileOption,
    as_json: bool = typer.Option(False, '--json', help="Emit the profile in schemas/profile.schema.json's shape"),
) -> None:
    """Print what this box's profile declares, as written and resolving nothing."""
    source = profile_path or profile.default_path()
    loaded = profile.load(source)
    if as_json:
        emit_json(loaded.as_dict())
        return
    render(loaded, source)


def render(loaded: profile.Profile, source: Path) -> None:
    """The machine and the file, then one row a key. The format's version is left to `--json`."""
    console.print(f'[bold]{loaded.machine}[/]  {paths.under_home(source)}', highlight=False)
    declared = {key: value for key, value in loaded.as_dict().items() if key not in {'machine', 'schema_version'}}
    width = max(len(key) for key in declared)
    for key, value in declared.items():
        console.print(f'{EVIDENCE_INDENT}{key:<{width}}  {spoken(value)}', markup=False, highlight=False)


def spoken(value: Any) -> str:
    """A value on one line: a list's names by spaces, and a pinned row with its versions beside it."""
    if isinstance(value, list):
        return ' '.join(spoken(item) for item in value)
    if isinstance(value, dict) and 'name' in value:
        versions = ', '.join(f'{key} {item}' for key, item in value.items() if key != 'name')
        return f'{value["name"]} ({versions})' if versions else value['name']
    if isinstance(value, dict):
        return ', '.join(f'{key} {spoken(item)}' for key, item in value.items())
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


@app.command(
    'init',
    epilog=(
        'Examples:\n\n'
        'dotfiles profile init --from-manifest install/manifests/archlinux-personal-workstation.yml '
        "--overlay '~/code/my-overlay' — a desk's profile, from its manifest, naming one overlay\n\n"
        'dotfiles profile init --from-manifest - — the manifest read from stdin, as git show prints it\n\n'
        'dotfiles profile init --machine my-laptop --platform archlinux — a profile for a box with no manifest'
    ),
)
def init_profile(
    from_manifest: str = typer.Option(
        None, '--from-manifest', metavar='PATH', help='Convert this manifest file, or - to read one from stdin'
    ),
    machine: str = typer.Option(
        None, '--machine', help="The box's name. Required without --from-manifest, and fills in a manifest that names none"
    ),
    platform: str = typer.Option(None, '--platform', help="The platform bundle's name, without --from-manifest"),
    overlays: list[str] = OverlayOption,
    profile_path: Path = ProfileOption,
    force: bool = typer.Option(False, '--force', help='Replace a profile already there'),
) -> None:
    """Write this box's profile, from an old manifest or from the box's name and platform.

    `--from-manifest` applies every rename the profile made. Each feature switch
    becomes the rows it gated, and renamed keys, axes and tool sets take their new
    names. Each comment block above a manifest key lands above the key it becomes.
    A manifest with `network_trust: fleet` needs `--overlay`. It reads the one file,
    so a manifest from any commit converts.
    """
    named_overlays = tuple(overlays or ())
    comments: dict[str, list[str]] = {}
    if from_manifest is not None:
        if platform:
            raise typer.BadParameter('the manifest names the platform, so --platform goes only without --from-manifest')
        text, source, stem = manifest_text(from_manifest)
        try:
            parsed = catalog.parse_yaml(text)
        except yaml.YAMLError as unparseable:
            raise profile.ProfileError(source, [f'will not parse as YAML — {unparseable}']) from unparseable
        built = profile_from_manifest.converted(
            parsed, source=source, machine=machine or '', fallback_machine=stem, overlays=named_overlays
        )
        comments = profile_from_manifest.carried_comments(text, parsed)
    else:
        if not machine or not platform:
            raise typer.BadParameter('name the box with --machine and --platform, or convert a manifest with --from-manifest')
        source = 'the command line'
        built = profile_from_manifest.blank(machine=machine, platform=platform, overlays=named_overlays)

    target = profile.write(built, profile_path, force=force, written_from=source, comments=comments)
    success(f'wrote {paths.under_home(target)} for {built.machine}')


def manifest_text(argument: str) -> tuple[str, str, str]:
    """The manifest's text, how a refusal names it, and the file stem that names a manifest without `machine:`."""
    path = Path(argument)
    if argument != '-' and not path.is_file():
        raise typer.BadParameter(f'{argument} is not a file', param_hint='--from-manifest')
    source, stem = ('the manifest on stdin', '') if argument == '-' else (argument, path.stem)
    try:
        return (sys.stdin.read() if argument == '-' else path.read_text(encoding='utf-8')), source, stem
    except (OSError, UnicodeDecodeError) as unreadable:
        raise profile.ProfileError(source, [f'cannot be read — {unreadable}']) from unreadable
