"""Managing the repo itself, and updating this installation of it.

`update` means what it means for any self-updating CLI — update this tool.
On a box that holds the clone, it pulls the clone and rebuilds the engine from
it. On any other box, it reinstalls the newest release from the package index
that uv's receipt records. Either way the base rides inside the engine, so the
engine is the one thing replaced. `apply` covers the machine, so there is nothing
left for a second meaning to take.

`pyselfupdate` is not used. It holds an index install to a version floor, and
`providers/uvtool.install` holds one to the uv.lock at its release's tag, as it
does for every tool this repo installs from an index.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import typer

from dotfiles import checkout
from dotfiles import github_release
from dotfiles import installed_engine
from dotfiles import paths
from dotfiles import python_index
from dotfiles import versions
from dotfiles.effects import Completed
from dotfiles.effects import Output
from dotfiles.effects import run
from dotfiles.output import console
from dotfiles.output import error
from dotfiles.output import hint
from dotfiles.output import success
from dotfiles.output import warn
from dotfiles.providers import uvtool
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

repo_app = typer.Typer(
    no_args_is_help=True,
    help='The dotfiles repository itself',
    epilog=(
        'Examples:\n\n'
        'dotfiles repo show — uncommitted changes, and the last commit\n\n'
        'cd "$(dotfiles repo path)" — go to the checkout from anywhere'
    ),
)

DEPLOYED_PREFIXES = ('apps/', 'configs/', 'shell/')
"""A change under one of these is deployed by a symlink, so pulling it leaves the
machine stale until the links are rebuilt. Anything else takes effect on its own."""


def held_clone() -> Path:
    """Where the repo commands work: the box's clone, refused on a box that holds none."""
    clone = paths.clone()
    if clone is None:
        raise Refusal('this box holds no clone of dotfiles', advice='its engine and base come from the package index: dotfiles update')
    return clone


def git(clone: Path, *args: str, output: Output = Output.QUIET) -> Completed:
    """Quiet by default, because most calls here are probes whose output decides the next step.

    `pull` passes STREAM, since it talks to the network and a silent pause reads as a hang.
    """
    return checkout.git(clone, *args, output=output)


@repo_app.command('show', epilog='Examples:\n\ndotfiles repo show — uncommitted changes, and the last commit')
def show() -> None:
    """Show the working tree and the last commit.

    Both calls are checked. Neither was, so outside a git repository this printed
    git's own `fatal: not a git repository` and exited 0 — a command reporting
    success while its whole output is an error message.

    Both also run *before* either is printed. A repository with no commits answers
    `git status` fine and `git log -1` with 128, so checking each just before
    printing it put a status line on stdout and then exited non-zero — a caller
    reading the code is told nothing was produced while the pipe holds half a
    document.
    """
    clone = held_clone()
    status = git(clone, 'status', '-sb')
    if not status.ok:
        raise Refusal(f'could not read the working tree at {clone}', advice='is DOTFILES_DIR pointing at the checkout?')

    last = git(clone, 'log', '-1', '--format=%h %s (%cr)')
    if not last.ok:
        raise Refusal(f'no commit to show in {clone}')

    console.print(status.transcript, end='', markup=False, highlight=False)
    console.print(last.transcript, end='', markup=False, highlight=False)


@repo_app.command(
    'path',
    epilog=('Examples:\n\ndotfiles repo path — where this box keeps the clone\n\ncd "$(dotfiles repo path)" — go there from anywhere'),
)
def path() -> None:
    """Print the repository path."""
    print(held_clone())


@repo_app.command('edit', epilog='Examples:\n\ndotfiles repo edit — open the checkout in $EDITOR')
def edit() -> None:
    """Open the repository in $EDITOR."""
    os.execvp(editor := os.environ.get('EDITOR', 'nvim'), [editor, str(held_clone())])


def update(
    check_only: bool = typer.Option(False, '--check', help='Report how far behind this engine is, without installing anything'),
) -> None:
    """Update this installation: from the clone where the box holds one, else from the package index.

    A box that holds the clone builds from it, so a commit landed there reaches
    the machine without waiting for a release. Every other box takes the newest
    release from the index that uv's receipt records. Both replace the engine, and
    the base inside it, then link `~` from a child started from the new engine.
    """
    clone = paths.clone()
    if clone is None:
        update_from_index(check_only)
    else:
        update_from_clone(clone, check_only)


def update_from_index(check_only: bool) -> None:
    """Reinstall the recorded index's newest release, held to its tag's lock, then link `~`.

    The reinstall replaces the virtualenv this interpreter is running from, so
    after it this process only starts the child and prints through code already
    loaded.
    """
    index = installed_engine.index_source()
    if index is None:
        declared = installed_engine.declared_indexes()
        lines = [f'uv tool install --force dotfiles --index {name}={url}' for name, url in declared.items()]
        came_from = installed_engine.source_named()
        raise Refusal(
            f'this engine came from {came_from}, and this box holds no clone, so update has no source for a newer one',
            advice='install it once from the package index, whose receipt every later update reads: '
            + (' or '.join(lines) or 'uv tool install --force dotfiles --index <name>=<url>'),
        )

    name, url = index
    page = python_index.project_url(url, installed_engine.NAME)
    try:
        newest = python_index.newest_of(python_index.listed(page))
    except github_release.Unreadable as unreadable:
        raise Refusal(f'could not ask the {name} index for dotfiles: {unreadable}') from unreadable
    if newest is None:
        raise Refusal(f'the {name} index lists no release of dotfiles at {page}')

    installed = installed_engine.version()
    behind = (versions.parse(installed) or ()) < (versions.parse(newest) or ())
    if check_only:
        console.print(f'[bold]engine[/] dotfiles {installed or "(unknown)"}, and the {name} index serves {newest}')
        raise typer.Exit(ExitCode.DRIFT if behind else ExitCode.CONVERGED)
    if not behind:
        success(f'dotfiles {installed} is the newest release on the {name} index')
        return

    hint(f'dotfiles {installed or "(unknown)"} is behind {newest} on the {name} index, so reinstalling it')
    installed_now = uvtool.install(installed_engine.index_entry(index, newest), offline=False, again=True)
    if not installed_now.ok:
        error(installed_now.detail)
        raise typer.Exit(ExitCode.ISSUE)
    success(installed_now.detail)

    linked = run(['dotfiles', 'symlinks', 'apply'], output=Output.STREAM).ok
    if not linked:
        error('the symlinks were not rebuilt; run: dotfiles symlinks apply')
    # `os._exit`, for the reason `update_from_clone` gives.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(ExitCode.CONVERGED if linked else ExitCode.ISSUE)


def update_from_clone(clone: Path, check_only: bool) -> None:
    """Pull the clone, and repair what no update has repaired yet.

    Two things a pull can invalidate, repaired in the order they have to happen.
    An engine built from another commit than HEAD is rebuilt first, because the
    relink has to run the pulled engine against the pulled base. Deployed files that moved leave
    the machine linked to paths that no longer exist, so the symlinks are
    rebuilt second, by a child started from the rebuilt venv. A rebuild always
    relinks, because an engine deploys the base inside it. The reinstall
    replaces the virtualenv this interpreter is running from, so after it this
    process only starts that child and prints through code already loaded.

    **Measured from the commit the last update repaired at, never from the HEAD
    before this pull.** Commits reach the checkout by other routes first: a commit
    made in it, a second scheduled job, or a `git pull` by hand. This pull then
    brings nothing, and measuring from it would skip commits nothing repaired.
    `paths.REPAIRED_FILE` holds that commit. It is written only when every
    repair that ran succeeded, so the next update retries a failed one.

    With nothing usable recorded, both repairs run. An absent record says nothing
    is known to have been repaired. Falling back to the HEAD before the pull would
    assume everything before it was.

    Neither repair happens in this process. After the pull, nothing about this
    interpreter is whole: it holds modules imported from the old source and will
    load any not yet imported from the new.
    """
    if check_only:
        raise typer.Exit(report_position(clone))

    checkout.report_stray_branch(clone)
    before = git(clone, 'rev-parse', 'HEAD')
    if not before.ok:
        raise Refusal(f'could not read HEAD in {paths.under_home(clone)}')

    # `--ff-only` rather than a plain pull: a merge commit here is a divergence
    # nobody meant to create, and a self-update that resolves it silently is the
    # same trap as checking out a tag over a working copy. It refuses, and the
    # person decides.
    # git's return code, not this tool's: a refused pull exits 1, which here means
    # DRIFT — the machine differs from its declaration, and nothing is wrong.
    # `--quiet` because this command reports the outcome itself, and git's
    # `Already up to date.` above a list of changes reads as a contradiction. A
    # refusal still reaches stderr. The hint stands in for git's progress lines, so
    # a slow fetch does not read as a hang.
    hint('checking for updates')
    if not git(clone, 'pull', '--ff-only', '--quiet', output=Output.STREAM).ok:
        raise Refusal('pull refused, and git said why above — a self-update never forces or resets')

    was, now = before.stdout.strip(), git(clone, 'rev-parse', 'HEAD').stdout.strip()
    pulled = commits_between(clone, was, now)
    success(f'pulled {len(pulled)} new commit(s)' if pulled else 'dotfiles is up to date')

    repaired = last_repaired(clone)
    rebuild = installed_engine.rebuild_reason(clone)
    if now == repaired and rebuild is None:
        return

    # One list from the last update onward, whether a commit arrived by this pull,
    # an earlier `git pull`, or a commit made in this checkout. Where it came from
    # is this command's bookkeeping, never something the reader acts on.
    list_changes(
        commits_between(clone, repaired, now) if repaired else pulled, 'Changes since your last update' if repaired else 'Changes pulled'
    )

    relink: str | None = 'no earlier update is recorded on this machine'
    if repaired is not None:
        changed = git(clone, 'diff', '--name-only', repaired, now).stdout.splitlines()
        deployed = [path for path in changed if path.startswith(DEPLOYED_PREFIXES)]
        relink = f'{len(deployed)} config file(s) changed' if deployed else None
    if not relink and not rebuild:
        hint('none of these changes touch a deployed file, and the engine is this commit, so there is nothing to apply')

    rebuilt = True
    if rebuild:
        hint(f'{rebuild}, so reinstalling dotfiles')
        rebuilt = reinstall(clone)

    linked = True
    if relink or rebuild:
        hint(f'{relink or rebuild}, so applying the symlinks')
        # A separate process, because this one is no longer whole. The pull
        # replaced the source under a running interpreter, and `engine.resources`
        # imports the resource modules lazily to keep `--help` fast — so the
        # repair loads a *new* `resources/packages.py` against the *old*
        # `dotfiles.resources` this process imported before the pull. Measured
        # 2026-08-10: `ImportError: cannot import name 'advice_for'`, for
        # a name that was present in the file on disk. Any update adding a name to
        # an eagerly-imported module and using it from a lazily-imported one does
        # this, so the fix is a fresh interpreter rather than an import order.
        linked = run(['dotfiles', 'symlinks', 'apply'], output=Output.STREAM).ok
        if not linked:
            error('the symlinks were not rebuilt, so this update is not recorded and the next one retries it')

    whole = linked and rebuilt
    if not rebuild:
        if not whole:
            raise typer.Exit(ExitCode.ISSUE)
        record_repair(clone, now)
        return

    # `os._exit`, not a return: `--reinstall` has deleted and recreated the
    # virtualenv this interpreter lives in, so any import from here on — including
    # the ones interpreter shutdown does on its own — reads files that no longer
    # exist. The record is the one write left, through modules already loaded, and
    # the buffers are flushed by hand because `_exit` skips that too.
    if whole:
        record_repair(clone, now)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(ExitCode.CONVERGED if whole else ExitCode.ISSUE)


def reinstall(clone: Path) -> bool:
    """`uv tool install --reinstall` from the clone, held to the lock the pull brought, as a tool rather than editable."""
    try:
        return installed_engine.install_from(clone)
    except installed_engine.EngineError as refused:
        error(f'{refused}, so the engine was not rebuilt')
        return False


def commits_between(clone: Path, older: str, newer: str) -> list[str]:
    """`git log --oneline` for what `newer` holds that `older` does not, newest first."""
    return git(clone, 'log', '--oneline', f'{older}..{newer}').stdout.splitlines()


def list_changes(commits: list[str], heading: str) -> None:
    if not commits:
        return
    console.print(f'\n{heading}:')
    for line in commits:
        console.print(f'  {line}')
    console.print()


def last_repaired(clone: Path) -> str | None:
    """The commit `update` last finished repairing this checkout at.

    None for a record naming another checkout, because both repairs bind to the
    checkout's path. None too for a commit this repository no longer holds, which
    cannot be diffed from.
    """
    try:
        recorded = json.loads(paths.REPAIRED_FILE.read_text())
        checkout_path, commit = recorded['checkout'], recorded['commit']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if checkout_path != str(clone) or not isinstance(commit, str):
        return None
    if not git(clone, 'cat-file', '-e', f'{commit}^{{commit}}').ok:
        return None
    return commit


def record_repair(clone: Path, commit: str) -> None:
    """Degrades to a warning: the repairs happened, and an unwritten record costs only a repeat."""
    try:
        paths.STATE_HOME.mkdir(parents=True, exist_ok=True)
        paths.REPAIRED_FILE.write_text(json.dumps({'checkout': str(clone), 'commit': commit}) + '\n')
    except OSError as unwritable:
        warn(f'could not record the repair under {paths.STATE_HOME}: {unwritable}')
        hint('the next update repeats these repairs')


def report_position(clone: Path) -> ExitCode:
    """`update --check`'s whole answer on a box with the clone. The read verbs report the same position off
    `.git` alone in their closing summary — `checkout.standing` — because a notice
    that spends a round trip at every prompt gets turned off.
    """
    if not checkout.fetch(clone):
        error('could not reach the remote')
        return ExitCode.ISSUE

    checkout.report_stray_branch(clone)

    position = checkout.read(clone)
    if position is None:
        hint('this checkout tracks no upstream branch — nothing to compare against')
    else:
        console.print(f'[bold]repo[/] {position.describe(dt.datetime.now(dt.UTC))}')

    rebuild = installed_engine.rebuild_reason(clone)
    if rebuild:
        console.print(f'[bold]engine[/] {rebuild}, not HEAD — run: dotfiles update')
    return ExitCode.DRIFT if rebuild or (position and position.behind) else ExitCode.CONVERGED
