"""This tool's own config file, as this machine currently answers it.

The counterpart to `profile requirements`, which reads the *declaration*: this
reads the *resolution*. A register entry can be answered at three rungs and the
value alone does not say which one won, so a machine pointed at a stale registry
by an export somebody made in October behaves perfectly and reports nothing. A
resolved value reports which layer set it.

`check` prints the attribution only on a finding, so this is how a machine where
everything resolved asks which rung it resolved through.
"""

from __future__ import annotations

from pathlib import Path

import typer

from dotfiles import bundle_service
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import routing
from dotfiles import session
from dotfiles import settings
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.providers import schedule
from dotfiles.refusal import Refusal

app = typer.Typer(
    no_args_is_help=True,
    help="This tool's own config file and what it resolves to",
    epilog='Examples:\n\ndotfiles config show — which file set each value, and what it resolved to',
)


@app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles config show — which file set each value, and what it resolved to\n\n'
        'dotfiles config show --json — the same, for a script'
    ),
)
def show(as_json: bool = typer.Option(False, '--json', help='Emit machine-readable output on stdout')) -> None:
    """Show what each setting resolves to, and which rung answered.

    Not a `cat` of config.toml. Two of the three rungs are environment variables
    and the file is the last of them, so what the file says and what the tool will
    do are different questions — and only the second one is ever the one being
    asked.

    The bundle service is reported here beside the registers even though it
    resolves through one rung rather than three. A reader sent here by a refusal
    that could not find one arrives asking what is declared, so an answer that
    omitted it would send them to `cat` after all. Its row says whether this box
    holds the secret that signs each call, and never prints the secret.

    The schedule is here for a sharper version of the same reason. It decides
    whether a background process runs on this machine and reaches the network on
    its own, and it is the one setting whose effect is invisible from the terminal
    that set it — so the question "does this box run a timer" has to be answerable
    without reading a unit file. `schedule.INTERVAL_SECONDS` is how often.

    The network row is the blocked list every apply routes by, read the way an
    apply reads it, with any entry it drops for not being a hostname.
    """
    config = settings.read_config()
    path = settings.config_file()
    service = bundle_service.read(config)
    # Never through a Session, which needs a machine name: the state this is most
    # worth running in is one where ~/.env answered nothing, and resolving a
    # machine first would exit before printing why.
    described = settings.describe(config, Path.home() / '.env')
    machine, unread = this_machine()
    decided = schedule.answer(machine, config)
    copy = routing.stacked_copy(paths.REPO_ROOT, machine.overlays, machine.coordinates) if machine else None
    routes = routing.read(offline=False, declared_at=copy)

    if as_json:
        emit_json(
            {
                'config_file': str(path),
                'exists': path.is_file(),
                'problem': config.problem,
                'settings': [
                    {
                        'name': entry.name,
                        'value': entry.value,
                        'source': entry.source,
                        'exists': entry.exists,
                        'advice': entry.advice,
                    }
                    for entry in described
                ],
                'bundle_service': {
                    'declared': service.service is not None or bool(service.problem),
                    'problem': service.problem,
                    bundle_service.URL_KEY: service.service.url if service.service else '',
                    'from_table': sorted(service.service.from_table) if service.service else [],
                    **{name: bool(service.service and getattr(service.service, name)) for name in bundle_service.FLAGS},
                    'secret': {
                        'path': str(bundle_service.secret_path()),
                        'held': bool(bundle_service.key_of(bundle_service.held_secret())),
                    },
                    'retired_remote_table': bundle_service.RETIRED_TABLE in config.values,
                },
                'network': {'blocked': sorted(routes.blocked), 'source': routes.source, 'dropped': list(routes.dropped)},
                'schedule': {'enabled': decided.wanted, 'setting': decided.setting, 'source': decided.where, 'profile_problem': unread},
            }
        )
        return

    console.print(f'[bold]{path}[/]  {"" if path.is_file() else "not present"}')
    if config.problem:
        console.print(f'  [red]cannot be read[/] — {config.problem}')
    console.print()

    width = max([len('BUNDLE SERVICE'), *(len(entry.name) for entry in described)])
    for entry in described:
        if not entry.answered:
            console.print(f'  {entry.name:<{width}}  [yellow]nothing names it[/]')
            console.print(f'  {"":<{width}}  {entry.advice}')
            continue
        missing = '' if entry.exists else '  [yellow](no file there)[/]'
        console.print(f'  {entry.name:<{width}}  {entry.value}{missing}')
        console.print(f'  {"":<{width}}  from {entry.source}')

    console.print()
    console.print(f'  {"BUNDLE SERVICE":<{width}}  {service_line(service)}')
    if service.service:
        # Every setting in the table, read from the one list that names them. Each
        # decides whether a document leaves the machine unasked.
        for name in bundle_service.FLAGS:
            console.print(f'  {"":<{width}}  {name} {"on" if getattr(service.service, name) else "off"} ({layer(service.service, name)})')
        held = bool(bundle_service.key_of(bundle_service.held_secret()))
        secret = paths.under_home(bundle_service.secret_path())
        console.print(f'  {"":<{width}}  {"signs with" if held else "[yellow]holds no secret at[/]"} {secret}')
    if bundle_service.RETIRED_TABLE in config.values:
        console.print(f'  {"":<{width}}  [yellow]{bundle_service.RETIRED_ADVICE}[/]')

    console.print()
    console.print(f'  {"NETWORK":<{width}}  {"blocks " + ", ".join(sorted(routes.blocked)) if routes.blocked else "blocks no host"}')
    console.print(f'  {"":<{width}}  {"from " + routes.source if routes.source else "no config declares network.blocked"}')
    if routes.dropped:
        console.print(f'  {"":<{width}}  [yellow]not hostnames, so they route nothing[/] — {", ".join(routes.dropped)}')

    console.print()
    console.print(f'  {"SCHEDULE":<{width}}  {"a check every " + schedule.cadence() if decided.wanted else "no periodic check"}')
    console.print(f'  {"":<{width}}  {decided.because()}')
    if unread:
        console.print(f'  {"":<{width}}  [yellow]the profile could not be read[/] — {unread}')


def this_machine() -> tuple[machines.Machine | None, str]:
    """The declaration this box's profile resolves to, or None and the reason it would not load.

    A box with no profile returns no reason, so `show` still prints the config's
    answer where nothing says what the box is. A profile that will not load
    returns its error, which `show` prints as `profile_problem` rather than
    reading the profile as silent.
    """
    if not profiles.default_path().is_file():
        return None, ''
    try:
        return session.Session.resolve().machine, ''
    except Refusal as failure:
        return None, str(failure)


def layer(found: bundle_service.Service, key: str) -> str:
    """Which layer decided one setting, the way the registers above say it.

    A resolved value reports which layer set it, and the failure this prevents is a
    plausible value rather than a wrong one. A setting here decides whether a
    document leaves the machine unasked, and unattributed beside rows that all carry
    `from {source}` it reads as declared on a machine that declared nothing.
    """
    return f'from {bundle_service.TABLE}.{key}' if key in found.from_table else 'this tool’s default'


def service_line(found: bundle_service.Configured) -> str:
    """One line for the bundle service, saying which of its three states this machine is in."""
    if found.problem:
        return f'[red]cannot be read[/] — {found.problem.splitlines()[0]}'
    if found.service is None:
        return f'[yellow]{bundle_service.UNCONFIGURED}[/]'
    return found.service.url
