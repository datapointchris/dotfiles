"""This box's profile: writing it, resolving it, and checking it.

`init` writes `~/.config/dotfiles/profile.yml`, from an old manifest or from a
box's name and platform. `show` resolves it into everything the box should have,
the tool sets and overlays it reaches included, and `show --raw` prints the file
as written. `check` validates the declaration with this box's profile in it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.text import Text

from dotfiles import catalog
from dotfiles import coordinates
from dotfiles import local_overlay
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import plan as planning
from dotfiles import profile
from dotfiles import profile_from_manifest
from dotfiles import settings
from dotfiles import validate
from dotfiles.commands import ProfileOption
from dotfiles.commands import QuietOption
from dotfiles.commands import VerboseOption
from dotfiles.commands import verbosity
from dotfiles.output import EVIDENCE_INDENT
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import emit_text
from dotfiles.output import hang
from dotfiles.output import hint
from dotfiles.output import section_line
from dotfiles.output import success
from dotfiles.resources import env
from dotfiles.session import Session
from dotfiles.vocabulary import ExitCode

app = typer.Typer(
    no_args_is_help=True,
    help="This box's profile: what it is, and what it installs",
    epilog=(
        'Examples:\n\n'
        'dotfiles profile show — everything this box should have, resolved\n\n'
        'dotfiles profile check — the declaration validated with this box in it\n\n'
        'dotfiles profile requirements — what to set by hand before an apply'
    ),
)

OverlayOption = typer.Option(None, '--overlay', help='An overlay path for the profile to name, in order; repeat it for more')

PLATFORM_NAMES = ', '.join(coordinates.PLATFORM_BUNDLES)
"""The names `--platform` takes, so its help and its refusals list the same ones."""


def precondition_note(precondition: planning.Precondition) -> str:
    """The `[amd_gpu]` suffix on a row, or '' where the item has no precondition.

    A named function rather than an f-string inside the render loop, because the
    escape is the whole content: rich reads `[amd_gpu]` as a style tag and swallows
    it silently, so an unescaped annotation is invisible on every entry that
    declares one. A value that exists only inside a printed
    sentence cannot be asserted without asserting the sentence — and asserting
    the row means pinning a terminal width, which belongs to whoever ran the
    command rather than to us.
    """
    return rf'  \[{precondition}]' if precondition else ''


@app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles profile show — everything this box should have, resolved\n\n'
        'dotfiles profile show --raw — the profile as written\n\n'
        'dotfiles profile show --json — the resolved plan, for a script'
    ),
)
def show_profile(
    profile_path: Path = ProfileOption,
    owner: str = typer.Option(None, '--owner', help='Only what this GitHub owner publishes'),
    raw: bool = typer.Option(False, '--raw', help='Print the profile as written, resolving nothing'),
    as_json: bool = typer.Option(False, '--json', help='Emit the resolved plan as JSON'),
) -> None:
    """Resolve this box's profile and print everything it should have.

    `--raw` is the file as written. Everything else is the resolution: the tool
    sets it reaches, the overlays above base, and each item with the selector
    that pulled it in. `--json` carries the same, with one row an item under
    `items`, each naming its `resource`, `name` and `executable`.
    """
    if raw:
        source = profile_path or profile.default_path()
        loaded = profile.load(source)
        if as_json:
            emit_json(loaded.as_dict())
            return
        render_written(loaded, source)
        return

    resolved = Session.resolve(profile_path, owner=owner).plan
    if as_json:
        emit_json({**resolved.machine.as_dict(), 'items': [item.as_dict() for item in resolved.items]})
        return
    render(resolved)


def section(name: str, detail: str) -> None:
    """One group of the resolution, in the columns every report's sections use.

    No mark, and that is the honest answer rather than a gap: this command resolves
    a *declaration* and measures nothing, so there is no verdict to put in front of
    the name. The column stays so a reader moving between this and `dotfiles plan`
    finds each section's detail in the same place.

    On stdout with the rows beneath it, unlike the reports, because here the
    listing is the answer and `--json` carries the same thing. Sending it through
    `render_row` would put a machine's declared plan on stderr and let `-q` remove
    it — so the rows keep their own widths and take `EVIDENCE_INDENT` alone, which
    is what makes a heading read as one.
    """
    console.print()
    console.print(section_line(' ', name, detail))


def render(plan: planning.Plan) -> None:
    machine = plan.machine
    console.print(f'[bold]{machine.name}[/]  {machine.platform_label}')

    section('coordinates', 'where this machine sits on each axis')
    for axis, value in machine.coordinates.as_dict().items():
        console.print(f'{EVIDENCE_INDENT}{axis:<16} {value}')

    if machine.tool_sets:
        section('tool sets', f'{len(machine.tool_sets)} composed from install/tool-sets/, in the order read')
        console.print(f'{EVIDENCE_INDENT}{" ".join(machine.tool_sets)}')

    if machine.overlays:
        section('overlays', f'{len(machine.overlays)} stacked above base, lowest first')
        for overlay in machine.overlays:
            console.print(f'{EVIDENCE_INDENT}{paths.under_home(overlay)}', markup=False, highlight=False)

    section('flags', f'{len(machine.flags)} feature switch(es) written to ~/.env')
    for flag, value in machine.flags.items():
        console.print(f'{EVIDENCE_INDENT}{flag:<26} {value}')

    if machine.requirements:
        section('by hand', f'{len(machine.requirements)} thing(s) apply will never supply')
        for requirement in machine.requirements:
            console.print(f'{EVIDENCE_INDENT}{requirement.path or requirement.name} — {requirement.description}')

    for stage in planning.Stage:
        items = plan.for_stage(stage)
        if not items:
            continue
        section(stage.name.lower(), f'{len(items)} item(s)')
        for item in items:
            console.print(
                f'{EVIDENCE_INDENT}{item.provider:<14} {item.name:<28} {item.reason.selector}{precondition_note(item.precondition)}'
            )

    # In the sections' own columns, because a bare count at column 0 is a shape no
    # report here uses: no name, so the number belongs to nothing on screen, and no
    # column, so it lines up with none of the groups it sums. `total` is the honest
    # name — this command resolves a declaration and measures nothing, so there is
    # no verdict to put in front of it.
    section('total', f'{len(plan.items)} item(s) this machine declares')


def render_written(loaded: profile.Profile, source: Path) -> None:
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
    'requirements',
    epilog=(
        'Examples:\n\n'
        'dotfiles profile requirements — what to set by hand before an apply\n\n'
        'dotfiles profile requirements --profile other.yml — the same for another box\n\n'
        'dotfiles profile requirements --safekeep — the files, as backup blocks'
    ),
)
def profile_requirements(
    profile_path: Path = ProfileOption,
    as_json: bool = typer.Option(False, '--json', help='Emit the register as JSON'),
    as_safekeep: bool = typer.Option(False, '--safekeep', help='Emit the files as safekeep [[back_up_paths]] blocks'),
) -> None:
    """What this box needs that `apply` will never supply.

    The register in base's `install/flags.yml` and each overlay's: values that
    must be set by hand below the OVERRIDES marker, and files that arrive from
    somewhere other than a tree. Everything a tree knows a box needs while
    deliberately not knowing its contents.

    Declaration, not state — it answers for any profile, including another box's,
    so it never reports whether a file is actually there. `dotfiles check` is the
    half that looks.
    """
    if as_json and as_safekeep:
        raise typer.BadParameter('--json and --safekeep are two formats of one answer; pick one')

    machine = Session.resolve(profile_path).machine

    if as_json:
        emit_json([requirement_dict(entry) for entry in machine.requirements])
    elif as_safekeep:
        emit_text(safekeep_block(machine))
    else:
        render_requirements(machine)


def requirement_dict(entry: machines.Requirement) -> dict[str, object]:
    return {
        'name': entry.name,
        'kind': 'file' if entry.is_file else 'value',
        'path': entry.path,
        'description': entry.description,
        'restore': entry.restore or (env.RESTORE if entry.is_file else 'set it below the OVERRIDES marker in ~/.env'),
        'tags': list(entry.tags),
        'backed_up': entry.backed_up,
        'consumers': list(entry.consumers),
        'narrowing': dict(entry.narrowing),
        'requires_values': list(entry.requires_values),
        'file_must_exist': entry.file_must_exist,
    }


def render_requirements(machine: machines.Machine) -> None:
    console.print(f'[bold]{machine.name}[/]')

    if values := machine.required_values:
        section('values', f'{len(values)} set by hand below the OVERRIDES marker in ~/.env')
        width = max(len(entry.name) for entry in values)
        for entry in values:
            requirement_row(entry.name, entry.description, width)
            # A shared path is set under its own variable or config key, so its
            # row names them as the env check and a template refusal do.
            if entry.name in settings.SHARED_PATHS:
                requirement_row('', settings.where_to_name(entry.name, Path('~/.env')), width)
            # A rebuild that sets the value and never puts the file there has a
            # machine that answers and cannot work, which is what `dotfiles check`
            # reports and what this listing owes a person doing it by hand.
            if entry.file_must_exist:
                requirement_row('', 'the file it names has to be there too', width)

    if files := machine.required_files:
        section('files', f'{len(files)} restored by hand, never written by apply')
        width = max(len(entry.path) for entry in files)
        for entry in files:
            requirement_row(entry.path, entry.description, width)
            # Only where it is not the default, so the one entry safekeep cannot
            # restore is the one that stands out rather than the one that blends in.
            if entry.restore:
                requirement_row('', entry.restore, width)
            # Restoring the file is half the job where it reads a value: a rebuild
            # that puts every file back and none of the values still has a machine
            # that cannot run them.
            if needed := [name for name in entry.requires_values if name in {value.name for value in machine.required_values}]:
                requirement_row('', f'needs {", ".join(needed)} set first', width)

    if not machine.requirements:
        # A section and an indented row, like the two groups above, rather than a
        # sentence at a two-space indent of its own. An empty register is an answer
        # to the same question `values` and `files` answer, and a reader scanning
        # the name column for it finds nothing where a heading should be.
        section('by hand', 'nothing')
        console.print(f'{EVIDENCE_INDENT}every file and value this machine needs is written by an apply')


def requirement_row(subject: str, detail: str, width: int) -> None:
    """One register row on stdout, its detail wrapped under its own column.

    Plain text rather than markup, because a description or a path may hold
    square brackets that are meant literally.
    """
    hang(Text(f'{EVIDENCE_INDENT}{subject:<{width}}  '), Text(detail), console)


SAFEKEEP_TAG = 'dotfiles'
"""So `safekeep restore --tag dotfiles` is exactly this register and nothing else."""


def safekeep_block(machine: machines.Machine) -> str:
    """The register as safekeep's own `[[back_up_paths]]` syntax.

    A block to paste rather than a whole config, and the distinction is not
    cosmetic: required-to-operate is a strict subset of worth-backing-up, so a
    generated config would silently drop ~/.ssh and every other file this repo
    has no opinion about. What can be generated is the part the repo can prove.

    Required *values* are named in a trailing comment rather than dropped. They
    have no path to back up — they live below the OVERRIDES marker in ~/.env —
    but a rebuild that restores every file and none of them still has a broken
    machine, and this is the only listing that knows both halves.
    """
    lines = [
        f'# The files {machine.name} needs that dotfiles will never write.',
        '# Generated by `dotfiles profile requirements --safekeep`.',
    ]

    for entry in machine.required_files:
        if not entry.backed_up:
            continue
        tags = ', '.join(f'"{tag}"' for tag in (SAFEKEEP_TAG, *entry.tags))
        # The declaration verbatim, variable and all. This block is generated *for* a
        # named machine and pasted *on* it, so expanding here would bake the generating
        # machine's answer into another machine's config — and an entry declared through
        # a variable is per-machine precisely because those differ. safekeep expands it
        # at the point of use.
        lines += ['', f'# {entry.description}', '[[back_up_paths]]', f'path = "{entry.path}"', f'tags = [{tags}]']

    if values := machine.required_values:
        lines += ['', '# No path to back up, and still needed on a rebuild — set below the OVERRIDES', '# marker in ~/.env:']
        lines += [f'#   {entry.name} - {entry.description}'.rstrip(' -') for entry in values]

    # Trailing newline because `emit_text` writes byte for byte, and this is
    # pasted into a TOML file rather than read on a terminal.
    return '\n'.join([*lines, ''])


@app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        "dotfiles profile check — the declaration validated with this box's profile in it\n\n"
        'dotfiles profile check --json — the findings, for a script'
    ),
)
def check_profile(
    profile_path: Path = ProfileOption,
    as_json: bool = typer.Option(False, '--json', help='Emit the findings as JSON'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Validate the declaration with this box's profile and its overlays in it.

    `dotfiles tool-sets check` is the commit gate, which reads base alone. This
    adds what only the box knows: the overlays its profile names, and the names
    each of their tool sets reaches. A base row that an overlay's tool set names
    and a commit renamed is found here, because base's CI cannot read an overlay.

    Exits 3 on an error and 0 on warnings alone.
    """
    verbosity(verbose, quiet)
    session = Session.resolve(profile_path)
    found = validate.declaration(catalog=lambda: session.catalog, machine=session.machine)
    if as_json:
        emit_json([finding.as_dict() for finding in found])
    else:
        render_findings(found)
    raise typer.Exit(ExitCode.ISSUE if validate.errors(found) else ExitCode.CONVERGED)


def render_findings(findings: tuple[validate.Finding, ...]) -> None:
    """Grouped by section, because that is the file a reader has to open next."""
    by_section: dict[str, list[validate.Finding]] = {}
    for finding in findings:
        by_section.setdefault(finding.section, []).append(finding)

    for section in sorted(by_section):
        console.print(f'\n[bold cyan]{section}[/]')
        for finding in by_section[section]:
            color = 'red' if finding.severity is validate.Severity.ERROR else 'yellow'
            console.print(f'  [{color}]{finding.severity:<7}[/] {finding.message}', highlight=False)

    broken, warned = len(validate.errors(findings)), len(findings) - len(validate.errors(findings))
    console.print()
    console.print(f'{broken} errors, {warned} warnings')


@app.command(
    'edit',
    epilog="Examples:\n\ndotfiles profile edit — open this box's profile in $EDITOR",
)
def edit_profile(profile_path: Path = ProfileOption) -> None:
    """Open this box's profile in $EDITOR."""
    path = profile_path or profile.default_path()
    if not path.is_file():
        raise profile.NoProfile(paths.under_home(path), ['is absent'])
    os.execvp(editor := os.environ.get('EDITOR', 'nvim'), [editor, str(path)])


@app.command(
    'init',
    epilog=(
        'Examples:\n\n'
        "dotfiles profile init --from-manifest old-desk.yml --overlay '~/code/my-overlay' "
        "— a desk's profile, from a saved manifest, naming one overlay\n\n"
        'git -C ~/dotfiles show <commit>:install/manifests/<name>.yml | dotfiles profile init --from-manifest - '
        "--local-overlay-from <commit> — a box's profile and its local overlay, from one commit\n\n"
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
    platform: str = typer.Option(None, '--platform', help=f"The box's platform, one of {PLATFORM_NAMES}. Required without --from-manifest"),
    overlays: list[str] = OverlayOption,
    local_overlay_from: str = typer.Option(
        None,
        '--local-overlay-from',
        metavar='COMMIT',
        help="Write ~/.config/dotfiles/local-overlay from this commit's nonfleet config and flag rows, and name it",
    ),
    profile_path: Path = ProfileOption,
    force: bool = typer.Option(False, '--force', help='Replace a profile, and a local overlay, already there'),
) -> None:
    """Write this box's profile, from an old manifest or from the box's name and platform.

    `--from-manifest` applies every rename the profile made. Each feature switch
    becomes the rows it gated, and renamed keys, axes and tool sets take their new
    names. Each comment block above a manifest key lands above the key it becomes.
    A manifest with `network_trust: fleet` needs `--overlay`. It reads the one file,
    so a manifest from any commit converts.

    `--local-overlay-from` reads the commit through the dotfiles clone. It writes
    the box's own dotfiles `config.toml` without the retired remote table, and the
    required files base does not declare, then names that overlay last.
    """
    named_overlays = tuple(overlays or ())
    if local_overlay_from:
        clone = paths.clone()
        if clone is None:
            raise local_overlay.LocalOverlayError(
                f'--local-overlay-from reads {local_overlay_from} through the dotfiles clone, and this box holds none',
                advice='clone dotfiles to ~/dotfiles, then run this again',
            )
        written = local_overlay.write(clone, local_overlay_from, force=force)
        named_overlays = (*named_overlays, paths.under_home(written.overlay))
        if written.dropped_remote:
            hint(
                f'{local_overlay.NONFLEET_CONFIG} at {local_overlay_from} named a remote table, which the overlay leaves out. '
                f'This box needs bundle_service.url in {paths.under_home(written.overlay / local_overlay.DEPLOYED_CONFIG)}, '
                'then: dotfiles bundle secret set'
            )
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
        if not machine:
            raise typer.BadParameter('name the box with --machine and --platform, or convert a manifest with --from-manifest')
        if not platform:
            raise typer.BadParameter(f'--platform is required without --from-manifest; one of: {PLATFORM_NAMES}')
        if platform not in coordinates.PLATFORM_BUNDLES:
            raise typer.BadParameter(f'{platform!r} names no platform; one of: {PLATFORM_NAMES}', param_hint='--platform')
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
