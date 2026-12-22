"""Deploying the repo into $HOME, and the jobs that follow it.

The deciding is `resources/symlinks.py`. What lives here is the epilogue, which
belongs with the deployment rather than at the end of a run: git needs somewhere
to write that is not this repo, and Hyprland, hypridle, dunst and Alloy have to
load the files the pass just deployed.

There is one deployment verb, because reconciling always prunes. A create-only
pass leaves a broken link behind whenever a source is deleted, and asks the
caller to know which kind of change they just made.
"""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

from rich.markup import escape

from dotfiles import coordinates as axes
from dotfiles import generations
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import err_console
from dotfiles.output import hint
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.resources import Verdict
from dotfiles.resources import symlinks
from dotfiles.session import Session
from dotfiles.symlinks import core

IDLE_DAEMON_EXIT_SECONDS = 5

ALLOY_RELOAD_URL = 'http://127.0.0.1:12345/-/reload'
ALLOY_RELOAD_SECONDS = 10
CURL_HTTP_ERROR = 22

GIT_CONFIG_STUB = """\
# This machine's git entry point, and the only file in this directory the repo
# does not own. Both of its jobs need it to be a real file rather than a symlink.
#
# It includes the shared config, which git does not find by itself under the name
# common.gitconfig. And it is where `git config --global` writes, which is the
# reason it must not be a link: git follows one when writing, so an entry point
# linked into the checkout takes an identity with it.
#
# It carries no [user] of its own. Identity arrives through local.gitconfig, and
# useConfigOnly refuses a commit while nothing has set one.
[include]
path = ~/.config/git/common.gitconfig
"""


def git_config_entry() -> Path:
    return Path.home() / '.config' / 'git' / 'config'


def home_gitconfig() -> Path:
    return Path.home() / '.gitconfig'


def local_identity_file() -> Path:
    """The identity the repo declares and never holds, which every workstation keeps in its own backup.

    Named for what it is to this repo — machine-local, like `~/.local/shell/local.sh`
    beside it — rather than for whose address it happens to carry. A name describing
    the owner claims a category the repo is not entitled to know, and it is wrong on
    the first machine that keeps a second identity for any other reason.
    """
    return Path.home() / '.config' / 'git' / 'local.gitconfig'


def idle_daemon_config() -> Path:
    return Path.home() / '.config' / 'hypr' / 'hypridle.conf'


def notification_daemon_config() -> Path:
    return Path.home() / '.config' / 'dunst' / 'dunstrc'


def identity_in(path: Path) -> str:
    """What git reads out of one file, rather than this guessing at config syntax."""
    result = run(['git', 'config', '--file', str(path), '--get', 'user.email'], output=Output.QUIET)
    return result.stdout.strip() if result.ok else ''


def ensure_git_config_entry() -> None:
    """Give `git config --global` somewhere to write that is not this repo.

    git writes to `~/.config/git/config` only while `~/.gitconfig` is absent, and
    it follows a symlink when writing, so the entry point has to exist, be real,
    and be the only one. Left as a link into the repo, following git's own "Please
    tell me who you are" hint on a fresh machine commits an identity into the
    checkout.

    A link here is unlinked rather than adopted. The symlink stage prunes an
    orphaned entry point first, but a machine reaching this out of order would
    otherwise write through it into the repo.
    """
    entry = git_config_entry()
    if entry.is_symlink():
        entry.unlink()
    if not entry.exists():
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(GIT_CONFIG_STUB)
        hint(f'created {entry}')
    retire_home_gitconfig()


def retire_home_gitconfig() -> Path | None:
    """Remove any `~/.gitconfig`, and answer where an identity in it should go.

    git prefers it over `~/.config/git/config` for reads and writes both, so one
    left behind silently out-ranks the entire include chain — the identity
    `local.gitconfig` supplies would resolve, and then lose to whatever is in here.

    An identity in it is never deleted. No tree ships an identity, so the file may
    hold the only copy of an address, and it moves to the machine-local identity
    file.
    """
    outranking = home_gitconfig()
    if not outranking.exists():
        # `exists()` follows a link, so a dangling one reads as absent here and
        # still has to be unlinked: left behind it is the write target git picks.
        if outranking.is_symlink():
            outranking.unlink()
        return None
    if identity := identity_in(outranking):
        err_console.print(f'  [red]✗[/] ~/.gitconfig holds {identity} and out-ranks ~/.config/git/config')
        hint(f'move it into {local_identity_file()}, then delete ~/.gitconfig')
        return local_identity_file()
    outranking.unlink()
    hint(f'removed {outranking} — the entry point is now {git_config_entry()}')
    return None


def epilogue(session: Session) -> None:
    """The jobs that follow a deployment, and belong with it rather than at the end
    of a run.

    git needs somewhere to write that is not this repo, and Hyprland, hypridle,
    dunst and Alloy each have to load the files the pass just deployed.

    The deploying itself belongs to the engine. What is left here is genuinely not
    the walk — carrying it would mean a second observe/diff/perform loop beside the
    resource's.

    hypridle is restarted only where Hyprland answered the reload, because the
    restart stops it before Hyprland's dispatcher starts the new one. dunst is
    reloaded only there too, because it runs inside that session.
    """
    ensure_git_config_entry()
    if reload_compositor(session.machine.coordinates):
        restart_idle_daemon()
        reload_notification_daemon()
    reload_telemetry_agent()


def unlink(session: Session) -> bool:
    """Remove what this repo deployed: what the current generation placed, then any link an older engine left.

    An engine before generations linked `~` straight into base and the overlays,
    so that pass runs on every box: a box that switched still holds the links of
    any file nothing has deployed since.

    A target holding a file the generation did not place is left alone and
    named, and the run is an issue rather than converged. The exit code is the
    half a caller reads, and the whole claim of this verb is that the machine is
    unconfigured afterwards.
    """
    home = session.home.resolve()
    err_console.print('[bold blue]Removing what this repo deployed[/]')
    boxed = symlinks.box(session)
    if session.held is not None:
        removed, kept = generations.withdraw(boxed, session.held)
    else:
        with generations.apply_lock(boxed.root) as held:
            removed, kept = generations.withdraw(boxed, held)
    err_console.print(f'[green]Removed {len(removed)} {"copies" if boxed.copying else "links"} the current generation placed[/]')

    for tree in (session.repo, *session.machine.overlays):
        for source, _, origin in reversed(list(core.sources(tree, session.machine.coordinates, home))):
            if source.is_dir():
                core.remove_symlinks(source, origin, target_dir=home)

    for target, because in kept:
        err_console.print(f'  [yellow]✗[/] ~/{target} ({because})')
    if kept:
        hint('this machine is not fully unconfigured; each path above is left exactly as it was found')
    return not kept


def show(session: Session, as_json: bool = False) -> None:
    """Every target the stack deploys, the tree that supplies it, and whether `~` holds it.

    Read from the stack rather than from `$HOME`, so a target that was never
    deployed appears here too.

    The rows and the closing count are this read's result, so they go to stdout
    where a pipe or a `--json` parser reads them.
    """
    observed = symlinks.RESOURCE.observe(session, session.plan)
    waiting = {
        change.item: change
        for change in symlinks.RESOURCE.diff(session.plan, observed)
        if change.item != symlinks.GENERATION_ITEM and not symlinks.orphan(change)
    }

    def verdict(target: str) -> str | None:
        if target in waiting:
            return str(waiting[target].verdict)
        return str(Verdict.STALE) if target in observed.differing else None

    if as_json:
        emit_json(
            {
                'machine': session.machine_name,
                'deploys_by': 'copy' if observed.copying else 'link',
                'deployed': [
                    {'target': f'~/{target}', 'from': placed.overlay, 'source': placed.source, 'verdict': verdict(target)}
                    for target, placed in observed.deployed.items()
                ],
                'orphans': [*(f'~/{target}' for target in observed.leaving), *(str(path) for path in observed.orphans)],
                'declared': len(observed.deployed),
                'not_deployed': sum(1 for target in observed.deployed if verdict(target) is not None),
            }
        )
        return

    for target, placed in observed.deployed.items():
        said = verdict(target)
        mark = '[green]→[/]' if said is None else '[yellow]✗[/]'
        note = '' if said is None else f'  ({said})'
        console.print(f'  {mark} ~/{target} ← {placed.overlay}:{placed.source}{note}')
    for target in observed.leaving:
        console.print(f'  [red]✗[/] ~/{target} (no tree declares it, so an apply removes it)')
    for path in observed.orphans:
        console.print(f'  [red]✗[/] {path} (source gone)')
    pending = sum(1 for target in observed.deployed if verdict(target) is not None)
    console.print(f'\n{len(observed.deployed)} declared, {pending} not deployed as declared')


def reload_compositor(coordinates: axes.Coordinates) -> bool:
    """Hyprland reads the config files the pass above just deployed, so the reload
    belongs with the deployment rather than at the end of a run.

    Keyed on the display stack, which is what put those files in the plan: the
    compositor is a fact about Wayland, not about Arch. True when Hyprland answered.
    """
    reloaded = coordinates.display_stack is axes.DisplayStack.WAYLAND and run(['hyprctl', 'reload'], output=Output.QUIET).ok
    if reloaded:
        err_console.print('Hyprland configuration reloaded')
    return reloaded


def restart_idle_daemon() -> None:
    """hypridle reads its config once, at start, and holds no watch on it. So each
    running hypridle that started before the deployed config's last write runs a
    config the machine no longer holds, and is restarted.

    Only that one. A restart while the desk is idle drops the pending `on-resume`,
    which is what clears logind's idle hint and records the return. The file's write
    time stands for its content, because git rewrites a file only when its content
    changes. hypridle prints no record of what it loaded to compare against.

    Never while a monitor's DPMS is off. The `on-resume` dropped then is the one that
    turns the display back on, and Hyprland does not wake it on input by itself.
    The next apply with the display on restarts it.

    Hyprland's dispatcher starts the new one, so it inherits the compositor's
    environment, as the one autostart.lua started at login did.
    """
    config = idle_daemon_config()
    if not config.exists():
        return
    written_ago = time.time() - config.stat().st_mtime
    listed = run(['ps', '-C', 'hypridle', '-o', 'pid=,etimes='], output=Output.QUIET)
    stale = [int(pid) for pid, running_for in map(str.split, listed.stdout.splitlines()) if int(running_for) > written_ago]
    if not stale:
        return
    dark = switched_off_monitors()
    if dark is None:
        err_console.print('  [red]✗[/] hypridle kept on its old config: Hyprland did not list its monitors')
        return
    if dark:
        err_console.print(f'hypridle kept on its old config while {", ".join(dark)} is off, so input still wakes it')
        return
    if not all(map(stopped, stale)):
        err_console.print('  [red]✗[/] hypridle ignored SIGTERM and keeps running the config it started with')
        return
    if run(['hyprctl', 'dispatch', 'hl.dsp.exec_cmd("hypridle")'], output=Output.QUIET).ok:
        err_console.print('hypridle restarted on the deployed config')
    else:
        err_console.print('  [red]✗[/] hypridle stopped, and Hyprland refused to start it again')


def reload_notification_daemon() -> None:
    """dunst reads its config once, at start, and holds no watch on it. So a running
    dunst that started before the deployed dunstrc's last write is told to read it
    again, as hypridle is restarted for its own.

    A reload leaves dunst's start time where it was, and dunst prints no record of
    what it loaded. So each later deploy reloads it again until dunst next starts,
    which re-reads the same files.
    """
    config = notification_daemon_config()
    if not config.exists():
        return
    written_ago = time.time() - config.stat().st_mtime
    listed = run(['ps', '-C', 'dunst', '-o', 'etimes='], output=Output.QUIET)
    if not any(int(running_for) > written_ago for running_for in listed.stdout.split()):
        return
    if run(['dunstctl', 'reload'], output=Output.QUIET).ok:
        err_console.print('dunst reloaded the deployed dunstrc')
    else:
        err_console.print('  [red]✗[/] dunst kept its old config: dunstctl reload failed')


def switched_off_monitors() -> list[str] | None:
    """The name of each monitor whose DPMS is off, or None where Hyprland answered
    with no list to read."""
    listed = run(['hyprctl', 'monitors', '-j'], output=Output.QUIET)
    try:
        monitors = json.loads(listed.stdout)
    except json.JSONDecodeError:
        return None
    return [monitor['name'] for monitor in monitors if not monitor['dpmsStatus']]


def stopped(pid: int) -> bool:
    """SIGTERM, then wait for the exit.

    The wait is what lets the new hypridle take the `org.freedesktop.ScreenSaver`
    bus name, which the old one holds until it exits. Without the name, an
    application's request to keep the screen awake reaches nobody. A zombie has
    exited, and only waits for Hyprland to reap it. uv's Python builds carry no
    `os.pidfd_open` to wait on instead.
    """
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    deadline = time.monotonic() + IDLE_DAEMON_EXIT_SECONDS
    while time.monotonic() < deadline:
        try:
            if Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()[0] == 'Z':
                return True
        except (FileNotFoundError, ProcessLookupError):
            return True
        time.sleep(0.05)
    return False


def reload_telemetry_agent() -> None:
    """Alloy reads its config directory only when told to, and the pass above may have
    deployed a file into it, under systemd and launchd alike.

    A box not running Alloy refuses the connection, which is the answer rather than
    a fault. A reload leaves every component whose config did not change running.
    Alloy answers a config it cannot load with a 400 and keeps running the last one,
    so nothing else would say the deployed file never took effect.
    """
    reloaded = run(
        ['curl', '--silent', '--fail-with-body', '--request', 'POST', ALLOY_RELOAD_URL], output=Output.QUIET, timeout=ALLOY_RELOAD_SECONDS
    )
    if reloaded.ok:
        err_console.print('Alloy configuration reloaded')
    elif reloaded.returncode == CURL_HTTP_ERROR:
        err_console.print(f'  [red]✗[/] Alloy refused the deployed config and keeps the last one: {escape(reloaded.stdout.strip())}')
