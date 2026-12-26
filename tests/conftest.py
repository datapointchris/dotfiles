"""Shared test fixtures.

An app is not importable by name: a command is `aws-profiles`, not
`aws_profiles.py`, and a filename with a hyphen and no extension is not a module
name. `load_app` loads one by path so its functions can still be called directly
rather than only exercised through a subprocess.
"""

import os
import subprocess

# Before typer is imported, because typer.rich_utils reads both of these at
# module scope and never again. `FORCE_TERMINAL` is True whenever GITHUB_ACTIONS
# is set, so on a runner typer renders usage errors in color and rich's
# highlighter splits the option name — `--source` arrives as
# `-\x1b[0m\x1b[1;36m-source`, and `assert 'No such option: --source' in stderr`
# cannot match. Locally it always matches, so the whole class of assertion passes
# on a desk and fails in CI. Eight tests did exactly that.
#
# `_TYPER_FORCE_DISABLE_TERMINAL` is typer's own escape hatch for this, read one
# line above the variable it overrides. Set here rather than in a fixture: by the
# time any fixture runs, the module-level constant is already computed.
os.environ.setdefault('_TYPER_FORCE_DISABLE_TERMINAL', '1')

# Rich fixes a console's width when COLUMNS is set as it is built, and GNU readline exports 80.
os.environ.pop('COLUMNS', None)
os.environ.pop('LINES', None)

import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402
import shutil  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402
from shutil import which  # bound here, so a test's patch on `shutil.which` does not reach the install guard
from types import ModuleType  # noqa: E402

import guards  # noqa: E402
import httpx2  # noqa: E402
import pytest  # noqa: E402
from e2e import levels  # noqa: E402
from fake_upstreams import FakeUpstreams
from guards import RemovedFromThisMachine  # noqa: E402
from guards import WouldInstall  # noqa: E402
from guards import WroteOntoThisMachine  # noqa: E402
from spies import executable
from spies import is_spy

from dotfiles import coordinates  # noqa: E402
from dotfiles import github_release  # noqa: E402
from dotfiles import logging as dotfiles_logging
from dotfiles import machine as machines  # noqa: E402
from dotfiles import session as sessions  # noqa: E402
from dotfiles import settings  # noqa: E402
from dotfiles import tool_homes  # noqa: E402
from dotfiles.privilege import Privilege  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

# The suite reads the checkout it lives in, whatever the shell says.
#
# `paths.repo_root()` lets `$DOTFILES_DIR` win wherever it names a directory, which
# is right for the CLI: `.zshenv` pins it to ~/dotfiles so a shell standing in a
# worktree cannot deploy that worktree's config over the machine's. It is wrong
# here — a run inside a worktree would exercise the worktree's code against
# ~/dotfiles's packages.yml and configs, green against a declaration the branch
# never touched.
#
# Here rather than in a fixture, because test modules read the declaration as they
# are collected. `tests/test_suite_checkout.py` holds this line with a child pointed
# at a decoy checkout.
os.environ['DOTFILES_DIR'] = str(REPO)

DESK_ENV_FILE = Path.home() / '.env'
"""The `~/.env` of whoever runs the suite, read before any test points `HOME` elsewhere."""


def declared_names() -> tuple[str, ...]:
    """Every name this repo's register says a machine has to answer.

    Read through `machine.requirements` rather than parsed out of
    `install/flags.yml`. That reader owns the register and knows two things a
    hand-parse of `required:` does not: a `required_files:` entry is named by the
    variables in its `path` rather than by its `name`, and every entry carries a
    narrowing. Each platform bundle therefore sees a different subset —
    `WINDOWS_USER` is `virtualization: wsl` — so the union over every bundle is
    what a test could resolve.
    """
    flag_data = machines.flags_declared(REPO)
    return tuple(
        sorted(
            {
                name
                for point in coordinates.PLATFORM_BUNDLES.values()
                for entry in machines.requirements(flag_data, '', point)
                for name in entry.declared_names
            }
        )
    )


def answerable_names() -> tuple[str, ...]:
    """Every variable that could answer over a scratch config file, so every one to clear.

    `SHARED_PATHS` adds its own keys and their `DOTFILES_`-prefixed twins, which the
    register does not all declare — `REPOS_REGISTRY` is named by no `required:` entry.
    """
    twins = {shared.env_var for shared in settings.SHARED_PATHS.values()}
    return tuple(sorted(set(declared_names()) | set(settings.SHARED_PATHS) | twins))


GIT_LOCATION = tuple(subprocess.run(['git', 'rev-parse', '--local-env-vars'], capture_output=True, text=True, check=True).stdout.split())
"""The variables that decide *which repository* a `git` command acts on, as git itself lists them.

Dropped for the whole session, because a dozen fixtures build a throwaway repo in
`tmp_path` and every one of them would otherwise operate on the caller's.

git exports these when it runs a hook, so the caller is routinely `git commit`
itself — and this held only by accident until worktrees. In a normal checkout
`GIT_DIR` is the relative `.git`, which resolves harmlessly inside whatever
directory a fixture had chdir'd to; in a worktree it is absolute, so `git init`
made a repo in `tmp_path` and the `git commit` after it wrote to the real one and
exited non-zero. Eighteen errors and three failures, under `pre-commit` only, on
a suite that passes when run directly.
"""

for variable in GIT_LOCATION:
    os.environ.pop(variable, None)

APPS_DIR = REPO / 'apps'


# Both opt-in tiers are declared here rather than beside the tests they gate.
# pytest only calls `pytest_addoption` on an *initial* conftest — the rootdir's —
# so the copy that lived in `tests/e2e/conftest.py` registered only when pytest
# was pointed straight at that directory, and `pytest tests/ --docker` failed
# with `unrecognized arguments`.
TIERS = {
    '--e2e': ('e2e', 'also run tests that reach the real network', 'reaches the real network; pass --e2e to run'),
    '--docker': (
        'docker',
        'run the container installs (tens of minutes each)',
        'installs a whole machine in a container; pass --docker to run',
    ),
    '--replants': (
        'replants',
        'run the mutation tests that spawn a pytest per mutant',
        'spawns its own pytest per mutant; pass --replants to run',
    ),
}


def pytest_addoption(parser):
    for flag, (_, help_text, _reason) in TIERS.items():
        parser.addoption(flag, action='store_true', default=False, help=help_text)
    parser.addoption(
        '--require-interpreters',
        action='store_true',
        default=False,
        help='refuse to run rather than skip when a test needs an interpreter this machine lacks',
    )
    parser.addoption(
        '--require-images',
        action='store_true',
        default=False,
        help='refuse to run rather than skip when an e2e level cannot start its container',
    )
    parser.addoption('--keep', action='store_true', default=False, help='leave e2e containers running afterwards')
    parser.addoption('--reuse', action='store_true', default=False, help='reuse a kept container and any built bundle')
    parser.addoption(
        '--installed',
        action='store_true',
        default=False,
        help='assert against the install already in the container instead of running one',
    )
    # Selection by environment cannot be `-k`, which matches test names too:
    # `-k offline` also matched `test_the_offline_run_never_resolved_a_version_online`
    # and so selected all four environments. The run started a second Arch
    # container, `docker rm -f` took the name from the Arch install running in
    # another process, and that install died at 137 looking like an OOM.
    # `tests/e2e/conftest.py` does the deselecting; the option has to be declared
    # here for the same reason the tiers above do.
    parser.addoption('--environment', default='', help='e2e environments to run, comma-separated (default: all)')
    # One knob for a rung of the ladder, because the rungs were addressed by a
    # file path and a flag combination and so had to be remembered. It selects
    # *and* sets the mode: `installed` and `full` are the same tests, and
    # `--installed` is the whole difference between them.
    parser.addoption(
        '--level', default='', help='one rung of the ladder, by name or number; `tests/e2e/levels.py` is what each costs and answers'
    )


INSTALLING = {
    ('go', 'install'),
    ('cargo', 'install'),
    ('cargo', 'binstall'),
    ('cargo-binstall', '-y'),
    ('npm', 'install'),
    ('uv', 'tool'),
    ('uv', 'python'),
    ('fnm', 'install'),
    ('pacman', '-S'),
    ('pacman', '-Syu'),
    ('yay', '-S'),
    ('apt-get', 'install'),
    ('apt-get', 'update'),
    ('apt', 'install'),
    ('brew', 'install'),
    ('brew', 'tap'),
    ('mas', 'install'),
    ('flatpak', 'install'),
}
"""Commands that would install something on the machine running the suite.

A pair rather than a binary name, because `go version` and `uv --version` are
reads a unit test may legitimately want and only the second word separates them.

A listed pair runs where the program PATH finds for it is one `spies.install_spy`
wrote, because a spy records its argv and installs nothing. Any other program is
refused, a fake a test wrote itself and a link to a real one included.

Removals are deliberately absent, and so are the two supervisors. Every test that
drives one puts a fake `brew`, `pacman`, `launchctl` or `systemctl` on PATH and
asserts the argv it was handed. The one call that pattern does not reach is
`no_stopping_this_machines_daemons`.
"""

REDIRECTED_STATE = 'Dir::State::lists='
"""The option that turns an `apt-get update` into a read of somebody else's directory.

`('apt-get', 'update')` is on the list above because the bare form rewrites
`/var/lib/apt/lists` and needs root for it. Pointed at a scratch directory it
writes only there, which is how `syspkg.apt_outdated` measures apt currency
without escalating — a read, and the guard has to be able to tell them apart.
"""

REDIRECTABLE = frozenset({('apt-get', 'update')})
"""The one denylisted pair a redirect makes harmless, named rather than inferred.

Every apt subcommand takes `Dir::State::lists`, and on `apt-get install` it moves
where the *index* is read from while the packages still land on the machine. So the
option cannot be read as "this is a read" on its own — the exemption is this pair
plus that option, and nothing else.
"""


UV_TOOL_SCRATCH = ('UV_TOOL_DIR', 'UV_TOOL_BIN_DIR', 'UV_CACHE_DIR')
"""Every place `uv tool install` writes, when offline keeps it from fetching a Python.

All three under the temp directory make the install a write there and nowhere
else. `uv tool install` alone, because `uv tool update-shell` edits the shell's own
startup files wherever these point.
"""


def would_change_this_machine(argv: tuple[str, ...], env: dict[str, str] | None = None) -> bool:
    """Whether a denylisted pair is really the form that writes to the machine."""
    if argv[:2] not in INSTALLING:
        return False
    environment = dict(os.environ) if env is None else env
    if argv[:3] == ('uv', 'tool', 'install') and uv_writes_only_under_tmp(environment):
        return False
    found = which(argv[0], path=environment.get('PATH', ''))
    if found is not None and is_spy(Path(found)):
        return False
    redirected = any(part.startswith(REDIRECTED_STATE) for part in argv)
    return not (redirected and argv[:2] in REDIRECTABLE)


def uv_writes_only_under_tmp(env: dict[str, str]) -> bool:
    scratch = Path(tempfile.gettempdir()).resolve()
    redirected = all(env.get(name) and Path(env[name]).resolve().is_relative_to(scratch) for name in UV_TOOL_SCRATCH)
    return redirected and env.get('UV_OFFLINE') == '1'


@pytest.fixture(autouse=True)
def logging_is_configured():
    """Unconfigured structlog writes to stdout, which the suite must never see.

    `main.root` configures it for every real invocation, so production is covered
    — but a test calling into `processes` or a provider directly never reaches that
    callback, and structlog's default `PrintLogger` would put debug lines on
    stdout, where a `--json` assertion is reading. Configured with no event log,
    so the console sink alone is live and nothing writes a file.

    Per test rather than per session, because a test that exercises `open_log`
    installs a file handler onto a `tmp_path` that is gone by the next one, and a
    bound `run_id` outlives the test that bound it. Both are cheap to redo and
    neither is cheap to debug.
    """
    dotfiles_logging.choose_console()
    dotfiles_logging.configure()
    dotfiles_logging.clear_run()


CALLER_VARIABLES = ('TRACEPARENT', 'TRACESTATE', 'BAGGAGE', 'CLAUDE_CODE_SESSION_ID', 'OTEL_RESOURCE_ATTRIBUTES')


@pytest.fixture(autouse=True)
def no_caller_from_the_shell_running_the_suite(monkeypatch):
    """Clear what a run record and a spawned brief read their caller from.

    A suite started inside a Claude Code session inherits its session id and trace,
    so a record or brief built in-process carried them there and not on CI. A test
    that wants a caller sets one.
    """
    for name in CALLER_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_tool_home_from_the_desk_running_the_suite(monkeypatch):
    """Clear each tool home a desk exports, and keep Go from fetching a toolchain.

    `processes.run` then hands a child the homes under the test's own `$HOME`.
    Inherited, `$CARGO_HOME` sends a stub rustup's `rustc` into the desk's own cargo
    bin. A test that leaves `HOME` alone reaches the desk's real Go, and a `go.work` above the checkout
    asking for a newer Go made each such call download one into the test's module cache.
    """
    for name in tool_homes.environment():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('GOTOOLCHAIN', 'local')


@pytest.fixture(autouse=True)
def a_blank_profile_and_a_data_home_of_its_own_for_every_test(monkeypatch, tmp_path_factory):
    """Clear `MACHINE`, give the default profile path a box that declares nothing, and a data home of its own.

    dotfiles refuses while `MACHINE` is set, in the environment or in `~/.env`, so a
    desk still exporting it would fail where CI passes. A test that never moves
    `HOME` reads the desk's own `~/.env`, so that one file answers no test. A test
    whose `HOME` is a sandbox still reads the sandbox's. A desk's own
    `~/.config/dotfiles/profile.yml` would answer a test that reads the default
    path, so the config directory is a fresh one holding a linux box's profile.
    The sandbox points it elsewhere again.

    The data home holds the generations every symlink pass writes, and a test that
    rooted its repo and home in tmp_path still wrote them into this desk's own.
    """
    monkeypatch.delenv('MACHINE', raising=False)
    read_env_file = sessions.declared_machine
    monkeypatch.setattr(
        sessions, 'declared_machine', lambda home=None: '' if (home or Path.home()) / '.env' == DESK_ENV_FILE else read_env_file(home)
    )
    config = tmp_path_factory.mktemp('config')
    (config / 'dotfiles').mkdir()
    (config / 'dotfiles' / 'profile.yml').write_text('schema_version: 1\nmachine: box\nplatform: linux\n')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(config))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path_factory.mktemp('data')))


@pytest.fixture(autouse=True)
def a_token_lookup_that_forgot_the_last_test():
    """Clear the memoized `github_token`, which is per-process and a suite is one.

    `github_release.github_token` caches so a refresh does not spawn `gh auth token`
    once per declared release. That is right for an invocation and wrong for a
    suite: a test setting `$GITHUB_TOKEN` would otherwise be answered with whatever
    the first test to ask happened to find, and the one it poisons is not the one
    that set it — which is a failure that moves when tests are reordered.

    Autouse rather than named by the tests that need it, because needing it is not
    visible from the test that breaks. Cleared before each test only: after one, a
    test's own patch of `github_token` may still stand in for the function.
    """
    github_release.github_token.cache_clear()


class ReachedTheNetwork(BaseException):
    """Raised where a test made an HTTP request, and deliberately not an `Exception`.

    `engine._measure` wraps every resource in `except Exception` and turns what it
    raised into a `Refusal`, so a guard raised as one is caught by the code under
    test: the request is refused, the run reports the resource as unexaminable, and
    the test passes its exit-code assertion having learned nothing.

    Same reasoning as `WouldInstall`, and as `matrix.harness.ReachedTheNetwork`.
    """


@pytest.fixture(autouse=True)
def no_network_from_a_test(request, monkeypatch):
    """Refuse every HTTP request outside the tiers that declare they make them.

    `tests/matrix/` guarded itself and nothing else did, so `tests/install/`,
    `tests/cli/` and `tests/resources/` could reach GitHub. Measured 2026-08-22:
    one `pytest tests/` spent 17 requests against the rate limit, and one test read
    `cli/v0.25.0`, which ichrisbirch had published that morning, rather than the
    version it wrote.

    That is the failure worth stopping. A test reading live upstream passes today
    and fails the week something ships, and the version it read is nowhere in the
    test.

    Guarded at `HTTPTransport.handle_request`, which sits between every caller and
    the socket — `httpx2.get` and a `Client` built somewhere else included. Our own
    `github_release.request` would prove only that nobody called that one, which is
    the gap `no_installing_on_this_machine` documents about `processes.run`.

    `tests/matrix/` patches it again with its own exception type, which its tests
    name in `pytest.raises`. A child conftest's autouse fixture runs after this one,
    so that one wins where both apply.
    """
    if request.node.get_closest_marker('e2e') or request.node.get_closest_marker('docker'):
        return

    def refuse(*_args, **_kwargs):
        raise ReachedTheNetwork('a test made an HTTP request — ask for the `upstreams` fixture, or mark the test e2e')

    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', refuse)


@pytest.fixture(autouse=True)
def no_installing_on_this_machine(request, monkeypatch):
    """Refuse a command that would change the box the tests run on.

    Not caution. A provider converted while the fixture that stubs its installer
    named only its two predecessors, and the resulting `pytest tests/` reached
    proxy.golang.org and rewrote `~/.local/share/go/bin/task` — green, and indistinguishable
    from a suite that had stubbed everything. The tier system already says which
    tests may reach the world; this is what makes the rest unable to.

    **Guarded at `subprocess`, not at `processes.run`.** Most of the package binds
    `run` at import (`from dotfiles.processes import run`), so a patch on the
    `processes` module never reaches those callers — which is exactly how the
    incident above got past a test that thought it had stubbed the runner. Every
    binding lands here.

    Denylisted argv only, so a test driving `git`, `bash` or `which` through the
    same door is untouched.
    """
    if request.node.get_closest_marker('e2e') or request.node.get_closest_marker('docker'):
        return

    def refuse_installs(original):
        def guarded(command, *args, **kwargs):
            argv = tuple(str(part) for part in command) if isinstance(command, list | tuple) else ()
            if would_change_this_machine(argv, kwargs.get('env')):
                raise WouldInstall(f'{" ".join(argv)} would install on this machine — stub the provider, or mark the test e2e')
            return original(command, *args, **kwargs)

        return guarded

    monkeypatch.setattr(subprocess, 'run', refuse_installs(subprocess.run))
    monkeypatch.setattr(subprocess, 'Popen', refuse_installs(subprocess.Popen))


@pytest.fixture(autouse=True)
def no_stopping_this_machines_daemons(request, monkeypatch):
    """Refuse the one supervisor call PATH shadowing does not already contain.

    Every other `systemctl` and `launchctl` in this package is reached only through
    a code path whose tests narrow PATH — `providers/schedule.py`'s through
    `fake_bin`, `ghrelease.supervise`'s through the `home` fixture — so a fake
    answers and the argv is what gets asserted. `systemd.disable` is the exception:
    `syspkg.stop_service` reaches it from a *displacement*, which a test stubs at
    `syspkg.uninstall` one line further on, and the manager deciding the branch is
    the machine's rather than the test's. On a developer machine that call stops
    a real daemon.

    A test that means to exercise it overrides `systemd.disable` with a spy of its
    own, which shadows this for the duration.
    """
    if request.node.get_closest_marker('e2e') or request.node.get_closest_marker('docker'):
        return

    def refuse(unit):
        raise WouldInstall(f'systemctl --user disable --now {unit} would stop a daemon on this machine — spy on it, or mark the test e2e')

    monkeypatch.setattr('dotfiles.providers.systemd.disable', refuse)


@pytest.fixture(autouse=True)
def no_writing_into_this_machines_own_directories(request, monkeypatch):
    """Refuse a write under the real `~/.config/dotfiles` or `$XDG_STATE_HOME/dotfiles`.

    **Guarded at `pathlib.Path` rather than at this package's writers**, because
    the two incidents that produced this arrived by different routes and only one
    of them went through a `dotfiles` function. Nothing in `src/dotfiles/` writes
    `config.toml` at all — a test computed the path itself and wrote it — so a
    wrap on `runs.write` and `status.record` would have caught the run records and
    watched the config go past.

    **Scoped to the two directories this tool owns**, so it is exact rather than
    broad: every other path a test touches is under `tmp_path` or is somebody
    else's, and a guard over the whole home would fire on `uv`, on coverage and on
    pytest itself.

    `guards.OWNED` reads the roots at its own import, while they still describe the
    operator's machine. A test redirecting `$XDG_STATE_HOME` moves what `paths`
    answers and moves nothing there, which is the point: the guard has to keep
    naming the place the test was supposed to be redirected away from.

    Both clauses of the predicate carry a caller. `status.record` names
    `paths.state_home()` itself, so `self == owned` is the only one that reaches it;
    every writer under `runs/` reaches the other.

    A directory sweep cannot do this job. A sync tool can put a peer's record into
    `runs/` while the suite is running, and a person or a second session can
    run a real verb on this box at the same time — so a new file there is not
    evidence of a leak, and the narrow filter that tried to tell them apart was
    reasoning from a premise `runs.write` does not hold to: it writes whatever
    `record.host` says, and a fixture is free to say another machine's name.
    """
    if request.node.get_closest_marker('e2e') or request.node.get_closest_marker('docker'):
        return

    def refuse_if_real(original, verb):
        def guarded(self, *args, **kwargs):
            for owned in guards.OWNED:
                if self == owned or owned in self.parents:
                    raise WroteOntoThisMachine(
                        f"{verb} on {self} would write into this machine's own {owned} — "
                        f'redirect $XDG_STATE_HOME or $XDG_CONFIG_HOME, or mark the test e2e'
                    )
            return original(self, *args, **kwargs)

        return guarded

    for verb in ('write_text', 'write_bytes', 'touch', 'mkdir', 'symlink_to', 'unlink'):
        monkeypatch.setattr(Path, verb, refuse_if_real(getattr(Path, verb), verb))


@pytest.fixture(autouse=True)
def no_removing_this_machines_tool_homes(request, monkeypatch):
    """Refuse `shutil.rmtree` and `Path.unlink` under the real tool homes, the two calls `tool_homes.remove` makes.

    Equality is refused as well as descent, because `remove_rust` removes `RUSTUP_HOME` itself.
    """
    if request.node.get_closest_marker('e2e') or request.node.get_closest_marker('docker'):
        return

    def refuse_if_real(original, verb):
        def guarded(path, *args, **kwargs):
            target = Path(path)
            for root in guards.TOOL_HOMES:
                if target == root or root in target.parents:
                    raise RemovedFromThisMachine(
                        f"{verb} on {target} would remove from this machine's {root} — "
                        "point HOME at the test's own directory, or mark the test e2e"
                    )
            return original(path, *args, **kwargs)

        return guarded

    monkeypatch.setattr(shutil, 'rmtree', refuse_if_real(shutil.rmtree, 'rmtree'))
    monkeypatch.setattr(Path, 'unlink', refuse_if_real(Path.unlink, 'unlink'))


def pytest_configure(config):
    """A level sets the modes it means, before anything is collected.

    `--level full` has to imply `--docker` or the tier deselection below skips
    every test it just asked for; `--level installed` has to imply `--installed`
    or it runs the twenty-four-minute version of itself. Both are what makes one
    knob a rung rather than a third thing to combine by hand.

    Written onto the option values rather than checked at each use site, so
    everything downstream keeps reading the flags it already read.
    """
    if not (wanted := str(config.getoption('--level')).strip()):
        return

    level = levels.resolve(wanted)
    if level.docker:
        config.option.docker = True
    if level.installed:
        config.option.installed = True


def pytest_collection_modifyitems(config, items):
    """Deselect an opt-in tier unless it is asked for.

    Here rather than in `addopts`, which forge owns: a deselection written there
    is erased by the next sync-pyproject run.

    `get_closest_marker` rather than `in item.keywords`: keywords carry every
    ancestor node's name as well as the markers, so the membership test also
    matched every test under a *directory* named `e2e` — silently skipping the
    whole container suite, which is marked `docker` and asked for with `--docker`.
    """
    for flag, (marker, _help, reason) in TIERS.items():
        if config.getoption(flag):
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if item.get_closest_marker(marker):
                item.add_marker(skip)

    resolve_interpreters(config, items)


def resolve_interpreters(config, items):
    """Skip what needs a missing interpreter, or refuse the whole run.

    `tests/shell` drives real bash and zsh, `tests/install/test_pluginsync.py` a
    real tmux, and `tests/apps/test_worktree.py` a real tmux server. A machine
    without one should skip those cases and still run the rest; CI must do the
    opposite, because a runner image that has no zsh reports green having run a
    third of that directory. Both readings are right for their runner, which is
    why the marker only states the requirement and this decides what it means.

    The enforced set is read back off the collected items rather than written
    down anywhere, so it is exactly what the tests ask for. A workflow step
    proving two named binaries exist is a different claim that only looks like
    this one — it stays green after the last test needing them is deleted, and
    stays green when a new test starts needing a third.

    It reaches only what its invocation collected, which is the one thing about it
    that is easy to misread. Marks are spread across directories, so an invocation
    narrowed to one of them enforces a subset and reports nothing about the rest.
    `validate.yml` collects the whole suite under the flag for that reason.
    """
    required: set[str] = set()
    for item in items:
        required.update(marker.args[0] for marker in item.iter_markers('interpreter'))
    missing = sorted(name for name in required if shutil.which(name) is None)

    if config.getoption('--require-interpreters'):
        if missing:
            raise pytest.UsageError(f'--require-interpreters, but this machine has no {", ".join(missing)}')
        return

    for item in items:
        for marker in item.iter_markers('interpreter'):
            if shutil.which(marker.args[0]) is None:
                item.add_marker(pytest.mark.skip(reason=f'{marker.args[0]} is not installed'))


def load_app(name: str, platform: str = 'common') -> ModuleType:
    """Import an executable from apps/<platform>/ under a usable module name.

    The loader is used directly rather than through spec.loader, which is
    Optional and would need narrowing at every call.
    """
    path = APPS_DIR / platform / name
    module_name = name.lstrip('_').replace('-', '_')

    loader = importlib.machinery.SourceFileLoader(module_name, str(path))
    spec = importlib.util.spec_from_loader(module_name, loader)
    if spec is None:
        raise ImportError(f'could not load {path}')

    module = importlib.util.module_from_spec(spec)
    # Registered before it is executed, which is what importlib's own docs
    # prescribe. `dataclass` under `from __future__ import annotations` resolves
    # its string annotations through sys.modules[cls.__module__], so a module
    # missing from there dies at the decorator with an AttributeError about
    # NoneType that names neither the module nor the field.
    sys.modules[module_name] = module
    loader.exec_module(module)
    return module


@pytest.fixture(scope='session')
def aws_profiles():
    return load_app('_aws-profiles')


@pytest.fixture(scope='session')
def worktree_app():
    return load_app('worktree')


@pytest.fixture(scope='session')
def tmux_rearrange():
    return load_app('tmux-rearrange')


@pytest.fixture(scope='session')
def tmuxctl():
    return load_app('tmuxctl')


ANSWERED_BY_A_SHELL = 'set-by-a-shell-nothing-here-may-consult'
"""What a seeded name holds, spelled so a leak names itself in the failure."""


@pytest.fixture
def isolated_names() -> tuple[str, ...]:
    """`answerable_names` as a fixture, for a test whose subject is the set itself.

    A fixture rather than an import, because `import conftest` is ambiguous once
    `tests/resources/conftest.py` is collected alongside this one and resolves to
    whichever landed in `sys.modules` first.
    """
    return answerable_names()


@pytest.fixture
def a_shell_that_answers_everything(monkeypatch: pytest.MonkeyPatch) -> tuple[str, ...]:
    """Export every name `no_ambient_answer` clears, before it clears them.

    The isolation is otherwise exercised on one machine in the fleet. `~/.env`
    exports `WINDOWS_USER` on a WSL box and nowhere else, and CI sets no variable
    at all — so on every desk but that one, and on every runner, the clearing has
    nothing to clear and deleting it lands green. Seeding first makes each machine
    reproduce the condition, so the clearing is what the suite passes on.

    Seeded from `declared_names` while `no_ambient_answer` clears `answerable_names`.
    One source for both would put the register's half of the set behind a single
    call, and dropping it would delete the seed along with the clearing — leaving
    the two green together, which is the state this exists to make impossible.
    """
    for name in declared_names():
        monkeypatch.setenv(name, ANSWERED_BY_A_SHELL)
    return declared_names()


@pytest.fixture
def no_ambient_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, a_shell_that_answers_everything: tuple[str, ...]) -> Path:
    """A scratch `$XDG_CONFIG_HOME`, with every rung that could answer over it cleared.

    The returned path is where a test writes the config file it means to resolve.

    `settings.resolve` ends on the variable spelled exactly as declared, so a name
    in the register that no fixture clears answers from the shell that started
    pytest. `WINDOWS_USER` is that shape by design — a Windows account name is a
    fact about the machine rather than a setting of this tool, so it takes no
    `DOTFILES_` twin and `SHARED_PATHS` does not name it.

    The redirect is set after the clearing rather than before it. A `required_files:`
    entry naming `$XDG_CONFIG_HOME` in its `path` would put that name in the set, and
    in the other order this would delete the scratch home it had just pointed at.
    """
    for name in answerable_names():
        monkeypatch.delenv(name, raising=False)
    scratch = tmp_path / 'xdg-config'
    monkeypatch.setenv('XDG_CONFIG_HOME', str(scratch))
    return scratch


@pytest.fixture
def unprivileged() -> Privilege:
    """A `Privilege` that will not offer a prompt, which is what refuses.

    Every resource but `system` takes one and ignores it — `perform` carries it
    so that `observe` cannot — so a test of one of those wants the object that
    proves nothing escalated rather than a mock that would let it. `offer=False`
    is also what a non-interactive caller passes in production: root is acquired
    at the write now, so a bare `Privilege()` in a test would prompt for real.
    """
    return Privilege(offer=False)


@pytest.fixture
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A bin directory first on PATH, with the real system dirs still behind it.

    `/usr/bin:/bin` stays, or `git`, `bash` and `install` raise FileNotFoundError
    and a fixture cannot run its own helpers. Shadowing by name rather than
    emptying PATH is what keeps these tests from reading the machine they run on:
    without it, "dpkg-query refuses to answer" holds on Arch for the wrong reason
    and inverts on every Debian CI runner.

    The GNU userland directory rides behind those on macOS, where `/usr/bin/install`
    is the BSD one and has no `-D`. `sysconfig.apply` writes with `install -D` to
    create a parent directory the same way the privileged path does on a real
    machine, so without this the whole managed-file suite fails against a flag the
    platform never had. Resolved through `install` itself rather than by naming
    Homebrew's path, because that path differs between Intel and Apple silicon.
    """
    directory = tmp_path / 'bin'
    directory.mkdir()
    system = [Path(found).parent for name in ('install',) if (found := shutil.which(name))]
    behind = [str(path) for path in system if path not in (Path('/usr/bin'), Path('/bin'))]
    monkeypatch.setenv('PATH', os.pathsep.join([str(directory), *behind, '/usr/bin', '/bin']))
    return directory


@pytest.fixture
def home(tmp_path: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory of the test's own, holding `.local/bin`, and a PATH that finds no program of the desk's.

    `PATH` is that `.local/bin` and then `fake_bin`, with no system directory behind
    them. So a test finds what it installed, and a `systemctl` it wrote no fake for is
    missing rather than the desk's own. A test that runs `git` or `bash` adds them.

    The four XDG variables point inside it, because whatever resolves one of those
    directories reads the variable ahead of `$HOME`. A desk exports them. Inherited,
    `$XDG_CONFIG_HOME` sends a test's unit file into that desk's real
    `~/.config/systemd/user`, and `$XDG_CACHE_HOME` hands a test the last bundle that
    desk built.
    """
    root = tmp_path / 'home'
    (root / '.local' / 'bin').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(root))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(root / '.config'))
    monkeypatch.setenv('XDG_DATA_HOME', str(root / '.local' / 'share'))
    monkeypatch.setenv('XDG_STATE_HOME', str(root / '.local' / 'state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(root / '.cache'))
    monkeypatch.setenv('PATH', os.pathsep.join([str(root / '.local' / 'bin'), str(fake_bin)]))
    return root


@pytest.fixture
def upstreams(
    no_network_from_a_test: None, fake_bin: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> FakeUpstreams:
    """Every HTTP request this test makes, answered by one `FakeUpstreams` where the socket would be.

    Ordered after the guard, whose refusal it takes the place of.

    **The box is logged out of GitHub until the test logs it in**, with `$GITHUB_TOKEN`
    or a `gh` of its own in `fake_bin`. A credential changes which URL a download asks
    for, so a desk's real `gh` would send a test down a branch that no runner takes.

    `$SSL_CERT_DIR` is empty because no handshake happens here, and `httpx2.get` would
    otherwise load the real certificates on every call.
    """
    fake = FakeUpstreams()
    monkeypatch.setenv('SSL_CERT_DIR', str(tmp_path_factory.mktemp('no-certificates')))
    monkeypatch.delenv('GITHUB_TOKEN', raising=False)
    executable(fake_bin, 'gh', '#!/bin/sh\nexit 1\n')
    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', lambda _transport, request: fake.answer(request))
    return fake


@pytest.fixture
def tmux_socket() -> Iterator[Path]:
    """A control socket for a test's own tmux server, short enough to bind.

    Deliberately not under `tmp_path`, which is where it belongs and does not fit.
    A unix socket address is capped at 104 bytes on macOS, and pytest's temp root
    there is `/private/var/folders/<2>/<28>/T` before the per-test directory and
    the xdist worker's — so `tmp_path / 'tmux.sock'` measured 135 bytes and every
    real-tmux fixture died at setup with `File name too long`. Linux puts the same
    tree under `/tmp/pytest-of-<user>` and stays inside its 108, which is why three
    files' worth of these tests passed everywhere they had ever been run.

    Still one socket per test and per parallel worker, which is the property the
    fixtures using it rely on and state. `mkdtemp` is what keeps that while being
    short: it invents the unique part atomically, so nothing has to pick a name two
    workers might both choose — the same reason those fixtures give for addressing
    a socket by path rather than by `tmux -L <name>`.

    `/tmp` rather than the default, because the default is the long one. It is a
    symlink to `/private/tmp` on macOS and the real thing on Linux; both are short.
    """
    directory = tempfile.mkdtemp(prefix='dfts', dir='/tmp')
    try:
        yield Path(directory) / 'tmux.sock'
    finally:
        # The server is killed by whoever started it. This is the directory around
        # the socket, which outlives it either way.
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def uv_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch `$UV_TOOL_DIR`, which is the knob uv itself honors.

    Here rather than beside the packages tests, because `tests/matrix/` builds the
    same directory as part of a whole synthetic machine and a fixture defined in
    one test package is invisible to another.
    """
    directory = tmp_path / 'uv-tools'
    directory.mkdir()
    monkeypatch.setenv('UV_TOOL_DIR', str(directory))
    return directory


@pytest.fixture
def release_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`$XDG_CACHE_HOME` is the real knob, so pointing it here patches nothing.

    Here for the reason `uv_tools` is, and it is the only upstream a test without
    a network may read: `matrix.harness.cached` writes it and
    `releases.cache_file()` re-reads the variable on every call.
    """
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    return tmp_path / 'cache' / 'dotfiles' / 'releases.json'


@pytest.fixture
def granted(fake_bin: Path) -> Privilege:
    """A `Privilege` whose sudo runs the command instead of dropping it.

    A fake that logged and exited 0 would let every write test pass without a file
    ever being written, which is the one result they must not be able to produce.

    Nothing calls `authorize` any more: root is acquired at the first write, so the
    fake answers `sudo -v` and then execs whatever it was handed.
    """
    executable(fake_bin, 'sudo', '#!/bin/sh\n[ "$1" = "-v" ] && exit 0\nexec "$@"\n')
    return Privilege()
