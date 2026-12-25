"""`apply`: in what order one run works, and what it says about the results.

The real walk runs over fake resources, against a small declaration in a real
checkout. What `apply` does to a machine it can change is `tests/matrix`, where
the resources are real too.
"""

from __future__ import annotations

import dataclasses as dc
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from matrix.harness import git_checkout
from matrix.harness import write_declaration
from spies import executable

from dotfiles import coordinates
from dotfiles import deploy
from dotfiles import engine
from dotfiles import output
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import reconcile
from dotfiles import tool_homes
from dotfiles import validate
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.event import Summary
from dotfiles.plan import Stage
from dotfiles.providers import bin_dir
from dotfiles.providers import cargo
from dotfiles.providers import gotool
from dotfiles.providers import npm
from dotfiles.providers import toolchain
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.vocabulary import ExitCode


def drift(item: str) -> Change:
    return Change('packages', Stage.TOOLS, item, Verdict.MISSING, repair=Repair.AUTOMATIC)


def by_hand(item: str) -> Change:
    return Change('packages', Stage.TOOLS, item, Verdict.MISSING, repair=Repair.BY_HAND, advice='do it by hand')


def unmeasurable(item: str) -> Change:
    """What an offline run fills up with: the bundle is the upstream, so a tool it
    carries no row for has no verdict at all."""
    return Change('packages', Stage.TOOLS, item, Verdict.UNKNOWN, repair=Repair.NONE, advice='extract a newer bundle')


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_bin: Path, runs_dir: Path) -> Path:
    """The checkout a run deploys, on a branch that is not `main`, with a home of its own.

    `curl` is shadowed because the epilogue posts to the telemetry agent's port.
    """
    (tmp_path / 'home').mkdir()
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    executable(fake_bin, 'curl', '#!/bin/sh\nexit 0\n')
    repo = git_checkout(write_declaration(tmp_path / 'repo', profile_path=profiles.default_path()), branch='feature')
    monkeypatch.setenv('DOTFILES_DIR', str(repo))
    return repo


def narrated(capsys: pytest.CaptureFixture) -> str:
    """What the run said, on one line, because where a row wraps depends on the terminal."""
    return ' '.join(capsys.readouterr().err.split())


# ─────────────────────────────────────────────────────────────────────────────
# What the run does with what it found
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures('box')
def test_a_group_is_announced_before_it_runs_rather_than_after(fake_resource: Callable[..., Any], capsys: pytest.CaptureFixture) -> None:
    """The longest part of a fresh install is one batched `apt-get install` over
    every declared package, and it returns its outcomes minutes later as one list.
    Announced on the first outcome, the screen stays blank through exactly the
    stretch a person is watching to see whether the run has hung. The measuring
    before it is the other long wait, so its row says what it cost."""
    fake_resource('packages', drift('ripgrep'), says='unpacking ripgrep', takes=0.1)

    reconcile.apply_machine(engine.Selection.of('packages'))

    said = narrated(capsys)
    assert re.search(r'packages examined \d\.\ds', said)
    assert said.index(f'1 item(s) {output.Phrase.TO_CONVERGE}') < said.index('unpacking ripgrep')


@pytest.mark.usefixtures('box')
@pytest.mark.parametrize(
    ('status', 'measured', 'actions'),
    [
        pytest.param(OutcomeStatus.DONE, 2, ['planned', 'done'], id='the-machine-changed'),
        pytest.param(OutcomeStatus.REFUSED, 1, ['unmeasured'], id='nothing-was-written'),
    ],
)
def test_a_later_stage_is_measured_again_only_once_something_changed(
    status: OutcomeStatus, measured: int, actions: list[str], runs_dir: Path, fake_resource: Callable[..., Any]
) -> None:
    """A row an install made measurable is acted on in the same run, and the record
    keeps the later finding alone. A refused row wrote nothing, so no later stage
    can read anything new and the run pays for one measurement."""
    link = Change('symlinks', Stage.SYMLINKS, '~/.zshrc', Verdict.UNKNOWN, repair=Repair.NONE)
    fake_resource('packages', drift('ripgrep'), status=status)
    symlinks = fake_resource('symlinks', link, later=(dc.replace(link, verdict=Verdict.MISSING, repair=Repair.AUTOMATIC),))

    reconcile.apply_machine(engine.Selection.of('packages', 'symlinks'))

    recorded = json.loads(next(runs_dir.glob('*.json')).read_text())['outcomes']
    assert symlinks.measured == measured
    assert [row['action'] for row in recorded if row['address'] == 'symlinks/~/.zshrc'] == actions


@pytest.mark.usefixtures('box')
def test_what_apply_declined_is_named_under_a_heading_with_its_shared_fix_once(
    fake_resource: Callable[..., Any], capsys: pytest.CaptureFixture
) -> None:
    """Printed as bare rows, these read as a continuation of whatever provider had
    acted last. A bundle with nothing to compare against is one fix for every item
    it left unmeasured, so the closing part names it once.

    **The one place the singular spelling is pinned**, written out rather than
    read from `Phrase.NEED_ATTENTION.heading`. An assertion that reads the member
    takes the same value the renderer took, so a typo in the second wording
    reaches a screen with the suite green.
    """
    fake_resource('packages', by_hand('atuin'), unmeasurable('doit'), unmeasurable('syncer'))

    reconcile.apply_machine(engine.Selection.of('packages'))

    said = narrated(capsys)
    assert 'deploying from branch feature, not main' in said
    assert 'needs attention' in said
    assert said.split(str(output.Phrase.COULD_NOT_BE_MEASURED))[-1].count('extract a newer bundle') == 1


# ─────────────────────────────────────────────────────────────────────────────
# The deployment epilogue
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures('box', 'fake_resource')
@pytest.mark.parametrize(
    ('selection', 'deployed'),
    [
        pytest.param(engine.Selection.of('packages'), False, id='nothing-that-deploys'),
        pytest.param(engine.Selection.of('symlinks').capped_at(Stage.SYSTEM_UPGRADE), False, id='a-ceiling-below-the-symlinks'),
        pytest.param(engine.Selection.of('symlinks').capped_at(Stage.SYMLINKS), True, id='a-ceiling-at-the-symlinks'),
    ],
)
def test_the_epilogue_follows_a_walk_that_reached_the_symlinks(selection: engine.Selection, deployed: bool) -> None:
    """Every job in it is justified by the deployment before it, so a run that
    deployed nothing would act on files nobody wrote."""
    reconcile.apply_machine(selection)

    assert deploy.git_config_entry().exists() is deployed


@pytest.mark.usefixtures('box', 'fake_resource')
def test_no_part_of_a_run_hands_work_to_a_shell(fake_bin: Path, tmp_path: Path) -> None:
    """Every shell on PATH logs its name here, so a new caller of
    `processes.run(['bash', ...])` is seen wherever it sits. A Wayland desk, because
    the display stack is what the epilogue's one gate asks about."""
    started = tmp_path / 'started'
    for name in ('bash', 'sh', 'zsh', 'dash', 'curl', 'hyprctl'):
        executable(fake_bin, name, f'#!/bin/sh\necho {name} >> {started}\n')
    profiles.default_path().write_text('schema_version: 1\nmachine: box\nplatform: archlinux\n')

    reconcile.apply_machine(engine.Selection.everything())

    assert set(started.read_text().split()) == {'curl', 'hyprctl'}


# ─────────────────────────────────────────────────────────────────────────────
# The machine the run is about
# ─────────────────────────────────────────────────────────────────────────────


def test_a_machine_has_a_label_whether_it_names_a_platform_or_coordinates() -> None:
    """A label is what a run's header prints and what a `platform:` narrowing
    matches. Arch-on-WSL is the case the coordinate split exists for: it has no
    `platform:` key to read one from, and derived it lands on the pacman answer."""
    arch_on_wsl = dc.replace(coordinates.PLATFORM_BUNDLES['archlinux'], virtualization=coordinates.Virtualization.WSL)

    assert {label: coordinates.platform_label(bundle) for label, bundle in coordinates.PLATFORM_BUNDLES.items()} == {
        label: label for label in coordinates.PLATFORM_BUNDLES
    }
    assert coordinates.platform_label(arch_on_wsl) == 'archlinux'


# ─────────────────────────────────────────────────────────────────────────────
# Where a stage finds what an earlier stage installed
# ─────────────────────────────────────────────────────────────────────────────


def test_every_directory_an_installer_writes_binaries_to_is_on_the_run_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Installing into a directory no later stage can see is a silent failure: the
    tool installs correctly and every non-interactive check reports it missing.

    Asked of the function each provider places binaries with, and of the prefix
    npm sets, rather than of the constant `TOOL_PATH_DIRS` is built from. A
    provider that resolves its own directory then fails here.
    """
    monkeypatch.setenv('HOME', str(tmp_path))

    written_to = {gotool.gobin(), cargo.cargo_bin(), bin_dir(), tmp_path / npm.PREFIX / 'bin'}
    declared = {Path(entry.replace('$HOME', str(tmp_path))) for entry in toolchain.TOOL_PATH_DIRS}

    assert written_to <= declared, f'installers write to {written_to - declared}, which no stage can see'


def test_the_non_interactive_shell_sees_what_the_run_installed() -> None:
    """`.zshenv` is the PATH a script, an SSH command, a timer and an LSP spawned
    outside a login shell all get. Anything only `.zshrc` adds exists for a human
    at a prompt and for nobody else. Every entry is asked for, `/usr` ones
    included, because nothing else puts `go` on a Mac's PATH.
    """
    zshenv = (paths.repo_root() / 'configs' / 'common' / '.config' / 'zsh' / '.zshenv').read_text()
    exported = [line for line in zshenv.splitlines() if line.startswith('export PATH=')]
    assert exported, '.zshenv no longer sets PATH'

    line = exported[0]
    for variable, place in tool_homes.environment(Path('$HOME')).items():
        line = line.replace(f'${variable}/', f'{place}/')
    for directory in toolchain.TOOL_PATH_DIRS:
        assert directory in line, f'{directory} is on the run PATH but not on a non-interactive shell PATH'


# ─────────────────────────────────────────────────────────────────────────────
# Which declaration errors stop which run
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('section', 'resources', 'stops'),
    [
        pytest.param('symlinks', ('packages',), False, id='a-collision-does-not-stop-a-run-that-deploys-nothing'),
        pytest.param('tool-set', ('symlinks',), True, id='a-tool-set-nothing-can-load-stops-everything'),
    ],
)
def test_a_fault_no_provider_owns_is_gated_by_the_resource_it_names(section: str, resources: tuple[str, ...], stops: bool) -> None:
    """`symlinks` is a resource, so its fault concerns that resource alone. `tool-set`
    is neither a resource nor a provider's section, and gates every run because it
    was traced to no resource rather than to all of them.
    """
    broken = (validate.Finding(section, validate.Severity.ERROR, 'measured elsewhere'),)

    assert bool(reconcile.gating(broken, engine.Selection(resources=resources))) is stops


@pytest.mark.usefixtures('fake_resource')
def test_a_broken_declaration_stops_the_run_it_concerns_and_no_other(box: Path, capsys: pytest.CaptureFixture) -> None:
    """The one exit that measured something without walking the machine, so it closes
    on a verdict line. The gate fires before `--json` has emitted anything, so its
    row goes to stderr and stdout stays empty."""
    write_declaration(box, packages={}, profile={'platform': 'linux', 'uv_tools': ['ruff']}, profile_path=profiles.default_path())

    stopped = reconcile.apply_machine(engine.Selection.everything(), as_json=True)

    written = capsys.readouterr()
    said = ' '.join(written.err.split())
    assert stopped is ExitCode.ISSUE
    assert re.search(r'profile .*ruff.*nothing safe to apply', said)
    assert written.out == ''

    assert reconcile.apply_machine(engine.Selection.of('symlinks')) is ExitCode.CONVERGED


# ─────────────────────────────────────────────────────────────────────────────
# How a run closes
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('changed', 'failed', 'deferred', 'unmeasured', 'line'),
    [
        pytest.param(
            11, ['claude-code'], [], [], '11 item(s) {CHANGED}; 1 item(s) {DID_NOT_CONVERGE}: claude-code', id='a-failure-keeps-the-count'
        ),
        pytest.param(0, ['claude-code'], [], [], '1 item(s) {DID_NOT_CONVERGE}: claude-code', id='a-count-of-nothing-is-left-out'),
        pytest.param(
            1, [], [by_hand('atuin')], [], '1 item(s) {CHANGED}; 1 item(s) {NEED_ATTENTION}', id='work-done-outranks-what-matched'
        ),
        pytest.param(
            0,
            [],
            [],
            [unmeasurable('doit'), unmeasurable('syncer')],
            '{NOTHING_TO_CHANGE}; 1 item(s) matched: theme v7.1.0; 2 item(s) {COULD_NOT_BE_MEASURED}: doit, syncer',
            id='an-idle-run-names-what-it-matched-and-could-not-measure',
        ),
    ],
)
def test_the_closing_line_says_what_the_run_did_and_what_it_left(
    changed: int, failed: list[str], deferred: list[Change], unmeasured: list[Change], line: str
) -> None:
    """The line a scheduled run and a bootstrap both end on, with every row above it
    scrolled away. A failure beside eleven repairs must not read as a run that
    repaired nothing, and `nothing to change` alone reads the same whether an entry
    was found current or never measured."""
    written = reconcile.applied_line(changed, failed, deferred, unmeasured, ['theme v7.1.0'])

    assert written == line.format(**{phrase.name: phrase for phrase in output.Phrase})


def test_only_a_run_narrowed_to_entries_names_what_it_matched() -> None:
    """A whole-machine apply matches hundreds of rows, and the count already answers
    for them. A run narrowed to named entries matched a handful."""
    planned = [
        Event('packages', Refusal('pacman is not installed')),
        Event('packages', Summary('2 of 2 installed', examined=(Examined('custom/theme', 'theme v7.1.0'), Examined('~/.env')))),
    ]

    assert reconcile.matched_under_entries(planned, frozenset({'theme'})) == ('custom/theme theme v7.1.0', '~/.env')
    assert reconcile.matched_under_entries(planned, frozenset()) == ()
