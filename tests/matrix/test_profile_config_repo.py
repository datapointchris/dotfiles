"""The declaration side of the CLI: `profile`, `config` and `repo`.

Three nouns that read rather than reconcile. `profile` answers what a box
declares and whether the declaration holds together, `config` answers what this
tool's own config resolves to and which rung said so, and `repo` answers where
the checkout is. None of them measures the machine, which is what makes them the
part of the surface a synthetic declaration can pin completely.

Every case here builds its own declaration through the sandbox, so nothing is a
fact about the box running the suite.

`os.execvp` is intercepted for the whole module. `profile edit` and `repo edit`
replace the interpreter with `$EDITOR`, which under an in-process runner is the
pytest process — so the exec is recorded instead of performed. `$EDITOR` itself
stays the real knob, and what is asserted is the argv the command built.
"""

from __future__ import annotations

import dataclasses as dc
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from dotfiles import paths
from dotfiles import remote as transport
from dotfiles.output import EVIDENCE_INDENT
from dotfiles.vocabulary import ExitCode
from matrix.harness import MINIMAL_PROFILE
from matrix.harness import Invocation
from matrix.harness import Sandbox
from matrix.harness import git_checkout

# ─────────────────────────────────────────────────────────────────────────────
# Declarations the cases are built from
# ─────────────────────────────────────────────────────────────────────────────

TASK = 'github.com/go-task/task/v3/cmd/task'
MINE = 'github.com/datapointchris/mine'

TWO_OWNERS = {'go_tools': [{'name': 'task', 'package': TASK}, {'name': 'mine', 'package': MINE}]}
"""Two Go tools whose owners differ, which is the whole of what `--owner` filters on.

The owner is derived from `package` rather than declared — `catalog.owner_of` —
so these two rows are also what makes the derivation observable from the CLI.
"""

DECLARES_BOTH = {'machine': 'box', 'platform': 'linux', 'go_tools': ['task', 'mine']}

MAC = {'schema_version': 1, 'machine': 'mac', 'platform': 'macos'}
"""A machine this box is not, and could not be. `profile requirements --profile` must
answer about the profile rather than about the host."""

REGISTER = {
    'flags': [
        {'name': 'ENABLE_THING', 'description': 'a thing', 'default': True},
        {'name': 'ENABLE_OTHER', 'description': 'another', 'default': False},
    ],
    'required': [
        {'name': 'WINDOWS_USER', 'description': 'the Windows account name', 'consumers': ['shell/virtualization/wsl/mount.sh']},
        {'name': 'AQUA_ONLY', 'description': 'a value only a Mac needs', 'display_stack': 'aqua'},
    ],
    'required_files': [
        {'path': '~/.local/shell/local.sh', 'description': 'machine-local shell code'},
        {
            'path': '$XDG_CONFIG_HOME/safekeep/config.toml',
            'description': 'where the snapshots are',
            'restore': 'copy it from another machine',
            'tags': ['backup'],
        },
    ],
}
"""One register carrying every shape the three renderings have to survive: a value,
a value narrowed to a coordinate this machine is not, a file, and a file whose
restore is not safekeep's."""


def write_profile(sandbox: Sandbox, name: str, declared: Mapping[str, Any]) -> Path:
    """A second profile beside the one `declare` writes.

    Written directly rather than through `declare`, which replaces `packages.yml`
    and `flags.yml` on every call and would undo whatever the case declared first.
    """
    target = sandbox.repo.parent / f'{name}-profile.yml'
    target.write_text(yaml.safe_dump(dict(declared), sort_keys=False))
    return target


@pytest.fixture(autouse=True)
def never_replace_this_process(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    """Record what `edit` would exec instead of exec'ing it.

    `os.execvp` does not return: it replaces the running program, and the running
    program here is pytest. Autouse rather than opt-in, because the process it
    would take is the one collecting the rest of the module — a case that reaches
    it by accident ends the session rather than failing.

    Patched at `os`, which is stdlib, so nothing in `src/dotfiles/` is stubbed.
    """
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr('os.execvp', lambda file, args: calls.append((file, list(args))))
    return calls


# ─────────────────────────────────────────────────────────────────────────────
# profile show — the resolution
# ─────────────────────────────────────────────────────────────────────────────


def test_show_resolves_the_profile_at_its_default_path(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The common invocation names no profile, so the one under the config home answers."""
    ran = cli('profile', 'show', '--json')

    assert ran.exit_code == ExitCode.CONVERGED
    assert ran.document['machine'] == sandbox.machine


def test_every_group_of_the_resolution_is_a_named_section(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A reader moving between this and `dotfiles plan` finds each group's detail in
    one place, which is only true while every group here has a name in the column
    that report puts one in.

    The coordinates and the flags were the two that did not. Both were printed under
    a heading of their own shape, so the two labeled stage groups below them read as
    a different kind of thing from the two unlabeled ones above.

    The stage names are read off the resolution rather than typed, because which
    stages a machine reaches is a fact about its declaration.
    """
    sandbox.declare(packages=TWO_OWNERS, profile=DECLARES_BOTH)

    printed = cli('profile', 'show').stdout
    stages = {item['stage'] for item in cli('profile', 'show', '--json').document['items']}

    assert 'coordinates' in printed
    assert 'flags' in printed
    for stage in stages:
        assert stage in printed, f'{stage} has items and no section naming it'


def test_the_run_closes_with_the_count_in_the_sections_own_column(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A bare tally at column 0 has no name, so the number belongs to nothing on
    screen, and no column, so it lines up with none of the groups it sums.

    `total` rather than a verdict word: this command resolves a declaration and
    measures nothing, so there is nothing to be converged or wrong about.
    """
    sandbox.declare(packages=TWO_OWNERS, profile=DECLARES_BOTH)

    printed = cli('profile', 'show').stdout
    declared = len(cli('profile', 'show', '--json').document['items'])

    closing = printed.splitlines()[-1]
    assert closing.split() == ['total', f'{declared}', 'item(s)', 'this', 'machine', 'declares']


def test_every_item_names_the_selector_that_pulled_it_in(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The property that makes this an audit rather than a listing: under coordinate
    directories, "what does this machine get" stops being answerable by reading one place."""
    sandbox.declare(packages=TWO_OWNERS, profile=DECLARES_BOTH)

    selectors = {item['name']: item['selector'] for item in cli('profile', 'show', '--json').document['items']}

    assert selectors['task'] == 'profile:go_tools'
    assert selectors['uv'] == 'every machine'


def test_a_precondition_is_annotated_on_the_row_rather_than_swallowed_as_markup(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """`[amd_gpu]` is a rich style tag unless it is escaped, and unescaped the
    annotation had never once been visible on an entry that declared one."""
    sandbox.declare(
        packages={'go_tools': [{'name': 'mine', 'package': MINE, 'requires_amd_gpu': True}]},
        profile={'machine': 'box', 'platform': 'linux', 'go_tools': ['mine']},
    )

    ran = cli('profile', 'show', '--json')
    printed = cli('profile', 'show')

    assert [item['precondition'] for item in ran.document['items'] if item['name'] == 'mine'] == ['amd_gpu']
    assert '[amd_gpu]' in printed.stdout


@pytest.mark.parametrize(
    ('owner', 'expected'),
    [
        (None, ['go', 'mine', 'task', 'uv']),
        ('datapointchris', ['mine']),
        ('go-task', ['task']),
        ('nobody', []),
    ],
    ids=['no-owner-is-everything', 'one-owner', 'the-other-owner', 'an-owner-with-nothing'],
)
def test_owner_narrows_the_plan_to_what_one_github_owner_publishes(
    owner: str | None, expected: list[str], sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """`--owner` narrows rather than feeds. A provider whose entries all belong to
    someone else resolves to zero items and disappears — which is why the two
    toolchains are in the unfiltered answer and in neither filtered one.
    """
    sandbox.declare(packages=TWO_OWNERS, profile=DECLARES_BOTH)
    argv = ('profile', 'show', '--json') if owner is None else ('profile', 'show', '--owner', owner, '--json')

    ran = cli(*argv)

    assert ran.exit_code == ExitCode.CONVERGED
    assert sorted(item['name'] for item in ran.document['items']) == expected


# ─────────────────────────────────────────────────────────────────────────────
# profile requirements — the register
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize('rendering', [(), ('--json',), ('--safekeep',)], ids=['human', 'json', 'safekeep'])
def test_every_rendering_of_the_register_names_every_entry_in_it(
    rendering: tuple[str, ...], sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """Three formats of one answer, and the answer is what a rebuild needs. A
    rendering that dropped an entry would leave a machine broken in exactly the way
    the register exists to prevent — `--safekeep` names the values in a trailing
    comment rather than dropping them for having no path.
    """
    sandbox.declare(flags=REGISTER)

    ran = cli('profile', 'requirements', *rendering)

    assert ran.exit_code == ExitCode.CONVERGED
    assert 'WINDOWS_USER' in ran.stdout
    assert '~/.local/shell/local.sh' in ran.stdout
    assert '$XDG_CONFIG_HOME/safekeep/config.toml' in ran.stdout


def declared_in_register(ran: Invocation) -> list[str]:
    """Each entry by what identifies it — a value's name, a file's path."""
    return [entry['path'] or entry['name'] for entry in ran.document]


def test_a_register_entry_narrowed_to_another_coordinate_is_not_this_machine_s(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """Every coordinate is a narrowing key, not just `platform:`. `AQUA_ONLY` is
    declared for the display stack this Linux box does not have."""
    sandbox.declare(flags=REGISTER)

    named = declared_in_register(cli('profile', 'requirements', '--json'))

    assert named == ['WINDOWS_USER', '~/.local/shell/local.sh', '$XDG_CONFIG_HOME/safekeep/config.toml']


def test_the_register_answers_for_a_machine_the_entry_does_narrow_to(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The other half of the same claim, and the one that proves the narrowing is
    read rather than the entry simply being dropped."""
    sandbox.declare(flags=REGISTER)
    mac = write_profile(sandbox, 'mac', MAC)

    named = declared_in_register(cli('profile', 'requirements', '--profile', str(mac), '--json'))

    assert named[:2] == ['WINDOWS_USER', 'AQUA_ONLY']


def test_a_file_entry_carries_the_default_restore_and_a_value_entry_its_own(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """`restore` is only declared where safekeep is not the answer, so the default
    has to be supplied by the emitter rather than read off the entry."""
    sandbox.declare(flags=REGISTER)
    mac = write_profile(sandbox, 'mac', MAC)

    restores = {
        entry['path'] or entry['name']: entry['restore']
        for entry in cli('profile', 'requirements', '--profile', str(mac), '--json').document
    }

    assert restores['~/.local/shell/local.sh'] == 'restore it with safekeep'
    assert restores['$XDG_CONFIG_HOME/safekeep/config.toml'] == 'copy it from another machine'
    assert restores['WINDOWS_USER'] == 'set it below the OVERRIDES marker in ~/.env'


def test_the_safekeep_block_tags_every_file_dotfiles_and_keeps_the_path_unexpanded(
    sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """`safekeep restore --tag dotfiles` wanting exactly this register is the point
    of the tag. The path stays a literal because the block is generated for a named
    machine and pasted on it — expanding here bakes in the generating machine's
    answer.
    """
    sandbox.declare(flags=REGISTER)

    printed = cli('profile', 'requirements', '--safekeep').stdout

    assert 'path = "$XDG_CONFIG_HOME/safekeep/config.toml"' in printed
    assert 'tags = ["dotfiles", "backup"]' in printed
    assert 'tags = ["dotfiles"]' in printed


def test_a_machine_that_needs_nothing_by_hand_says_so(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """An empty section reads as a command that failed to find its file.

    In the columns `values` and `files` use, because it answers the same question
    they do — a reader scanning the name column for the register's answer finds it
    where the answer would be rather than at an indent of its own.
    """
    ran = cli('profile', 'requirements')

    heading, reason = [line for line in ran.stdout.splitlines() if line.strip()][-2:]
    assert heading.split() == ['by', 'hand', 'nothing']
    assert reason.startswith(EVIDENCE_INDENT)
    assert cli('profile', 'requirements', '--json').document == []


def test_json_and_safekeep_are_two_formats_of_one_answer_and_refuse_each_other(cli: Callable[..., Invocation]) -> None:
    ran = cli('profile', 'requirements', '--json', '--safekeep', catch_exceptions=True)

    assert ran.exit_code == ExitCode.USAGE
    assert 'pick one' in ran.stderr


# ─────────────────────────────────────────────────────────────────────────────
# profile check — the declaration validator
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True)
class Declared:
    """One whole declaration, as the files a case writes."""

    packages: dict[str, Any] | None = None
    profile: dict[str, Any] | None = None
    flags: dict[str, Any] | None = None
    files: Mapping[str, str] = dc.field(default_factory=dict)
    """Repo-relative extra files, for the two rules that are about `configs/`
    rather than about `install/`."""

    def write(self, sandbox: Sandbox) -> None:
        sandbox.declare(packages=self.packages, profile=self.profile or {'machine': 'box', 'platform': 'linux'}, flags=self.flags)
        for relative, text in self.files.items():
            target = sandbox.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)


GITCONFIG = 'configs/virtualization/wsl/.config/git/wsl.gitconfig'
COMMON = 'configs/common/.config/git/common.gitconfig'
INCLUDES_WSL = '[include]\n\tpath = ~/.config/git/wsl.gitconfig\n'
REGISTRY = 'configs/common/.config/dotfiles/config.yml'

SOUND = [
    pytest.param(Declared(), id='a-machine-that-declares-nothing'),
    pytest.param(
        Declared(packages=TWO_OWNERS, profile=DECLARES_BOTH),
        id='every-named-entry-exists',
    ),
    pytest.param(
        Declared(files={GITCONFIG: '[user]\n', COMMON: INCLUDES_WSL}),
        id='a-variant-gitconfig-an-include-names',
    ),
    pytest.param(
        Declared(files={COMMON: '[include]\n\tpath = ~/.config/git/overlay.gitconfig\n\tpath = ~/.config/git/local.gitconfig\n'}),
        id='an-include-by-a-fixed-name-base-never-ships',
    ),
    pytest.param(
        Declared(
            files={
                REGISTRY: 'repos_registry: ~/dev/repos.json\n',
                'configs/common/.config/other/config.toml': 'repos_registry = "~/dev/repos.json"\n',
            }
        ),
        id='two-copies-of-one-registry-path-that-agree',
    ),
]

WARNED = [
    pytest.param(
        Declared(packages={'cargo_packages': [{'name': 'fnm', 'binary_pattern': 'fnm-linux.zip'}]}),
        'cargo_packages',
        'declares binary_pattern but no github_repo',
        id='a-binary-pattern-with-no-repo-to-expand-it-against',
    ),
    pytest.param(
        Declared(files={COMMON: '[include]\n\tpath = ~/.config/git/gone.gitconfig\n'}),
        'gitconfig',
        "includes 'gone.gitconfig', which no variant ships",
        id='an-include-naming-a-variant-that-was-removed',
    ),
]

BROKEN = [
    pytest.param(
        Declared(packages=TWO_OWNERS, profile={'machine': 'box', 'platform': 'linux', 'go_tools': ['task', 'ghost']}),
        'go_tools',
        "names 'ghost', which no go_tools entry declares",
        id='a-profile-naming-a-tool-the-catalog-retired',
    ),
    pytest.param(
        Declared(profile={'machine': 'box', 'platform': 'linux', 'logged_in_clis': ['ghost']}),
        'auth',
        "names 'ghost', which has no probe in resources/auth.py",
        id='a-login-nothing-knows-how-to-ask-about',
    ),
    pytest.param(
        Declared(
            packages={
                'go_tools': [
                    {'name': 'task', 'package': TASK, 'config': ['.config/task']},
                    {'name': 'mine', 'package': MINE, 'config': ['.config/task']},
                ]
            }
        ),
        'config',
        '~/.config/task is the config of both go_tools/mine and go_tools/task',
        id='two-rows-naming-one-config-path',
    ),
    pytest.param(
        Declared(packages={'github_releases': [{'name': 'ghost', 'repo': 'nobody/ghost'}]}),
        'github_releases',
        "'ghost' has no installer function in providers/releases.py",
        id='a-release-nothing-knows-how-to-install',
    ),
    pytest.param(
        Declared(packages={'go_tools': [{'name': 'task'}]}),
        'go_tools',
        'task is missing required field(s) package',
        id='a-catalog-entry-missing-a-required-field',
    ),
    pytest.param(
        Declared(files={GITCONFIG: '[user]\n'}),
        'gitconfig',
        'common.gitconfig is missing, so no variant gitconfig is reachable',
        id='a-variant-with-nothing-to-include-it',
    ),
    pytest.param(
        Declared(files={GITCONFIG: '[user]\n', COMMON: '[core]\n'}),
        'gitconfig',
        'is deployed but no include names it',
        id='a-variant-no-include-names',
    ),
    pytest.param(
        Declared(files={'configs/virtualization/wsl/.config/git/virtualization.gitconfig': '[user]\n', COMMON: INCLUDES_WSL}),
        'gitconfig',
        "the virtualization value here is 'wsl', so it must be wsl.gitconfig",
        id='a-variant-named-for-its-axis-instead-of-its-value',
    ),
    pytest.param(
        Declared(
            files={
                REGISTRY: 'repos_registry: ~/dev/repos.json\n',
                'configs/common/.config/other/config.toml': 'repos_registry = "~/other/repos.json"\n',
            }
        ),
        'registry',
        'names more than one registry',
        id='two-copies-of-one-registry-path-that-disagree',
    ),
]

UNRESOLVABLE = [
    pytest.param({'machine': 'box'}, 'platform is required and missing', id='a-profile-that-says-nothing-about-what-it-is'),
    pytest.param({'machine': 'box', 'platform': 'mainframe'}, "'mainframe'", id='a-platform-bundle-that-does-not-exist'),
    pytest.param({'machine': 'box', 'platform': 'linux', 'brew_casks': ['ghostty']}, 'brew_casks', id='a-profile-key-nothing-reads'),
    pytest.param(
        {'machine': 'box', 'platform': 'linux', 'flags': {'ENABLE_GHOST': False}},
        'ENABLE_GHOST, which no flags.yml declares',
        id='a-flag-override-with-no-flag-behind-it',
    ),
]


@pytest.mark.parametrize(('declared', 'fragment'), UNRESOLVABLE)
def test_a_profile_that_cannot_resolve_is_refused_before_any_finding(
    declared: dict[str, Any], fragment: str, sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """A profile no reader can consume has no machine to check, so the refusal names the file and stops."""
    sandbox.declare(profile=declared, flags=REGISTER)

    ran = cli('profile', 'check', '--json', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    assert fragment in ran.stderr


@pytest.mark.parametrize('case', SOUND)
def test_a_sound_declaration_reports_no_finding_at_all(case: Declared, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    case.write(sandbox)

    ran = cli('profile', 'check', '--json')

    assert ran.exit_code == ExitCode.CONVERGED
    assert ran.document == []


@pytest.mark.parametrize(('case', 'section', 'fragment'), BROKEN)
def test_a_broken_declaration_is_an_error_the_check_refuses_on(
    case: Declared, section: str, fragment: str, sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """Exit 3 rather than 1: an invalid declaration is the archetypal Issue, since
    there is nothing `apply` can do to repair it."""
    case.write(sandbox)

    ran = cli('profile', 'check', '--json', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    found = [entry for entry in ran.document if entry['section'] == section and fragment in entry['message']]
    assert found, ran.document
    assert {entry['severity'] for entry in found} == {'error'}


@pytest.mark.parametrize(('case', 'section', 'fragment'), WARNED)
def test_a_declaration_worth_a_remark_still_converges(
    case: Declared, section: str, fragment: str, sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """Warnings alone exit 0. An entry nothing subscribes to is a fact about the
    rollout rather than a fault in the file, and a check that failed on it would be
    a check nobody could keep green."""
    case.write(sandbox)

    ran = cli('profile', 'check', '--json')

    assert ran.exit_code == ExitCode.CONVERGED
    found = [entry for entry in ran.document if entry['section'] == section and fragment in entry['message']]
    assert found, ran.document
    assert {entry['severity'] for entry in found} == {'warning'}


def test_a_catalog_that_will_not_load_short_circuits_every_later_finding(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """Everything downstream is measured *against* the catalog, so findings derived
    from a file that could not be parsed would describe a declaration nobody has."""
    sandbox.declare(
        packages={'go_tools': [{'name': 'task'}]},
        profile={'machine': 'box', 'platform': 'linux', 'logged_in_clis': ['ghost']},
    )

    ran = cli('profile', 'check', '--json', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    assert {entry['section'] for entry in ran.document} == {'go_tools'}


def test_the_human_rendering_counts_what_it_found(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The closing line is the answer for a reader who is not branching on the exit
    code."""
    sandbox.declare(packages=TWO_OWNERS, profile={'machine': 'box', 'platform': 'linux', 'go_tools': ['ghost']})

    ran = cli('profile', 'check', catch_exceptions=True)

    assert '1 errors, 0 warnings' in ran.stdout


# ─────────────────────────────────────────────────────────────────────────────
# profile edit
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('argv', 'target'),
    [(('profile', 'edit'), 'profile'), (('repo', 'edit'), '')],
    ids=['the-profile', 'the-repo'],
)
def test_edit_hands_the_path_to_the_editor_the_environment_names(
    argv: tuple[str, ...],
    target: str,
    sandbox: Sandbox,
    cli: Callable[..., Invocation],
    monkeypatch: pytest.MonkeyPatch,
    never_replace_this_process: list[tuple[str, list[str]]],
) -> None:
    monkeypatch.setenv('EDITOR', 'fake-editor')
    expected = str(sandbox.profile_path) if target else str(sandbox.repo)

    cli(*argv)

    assert never_replace_this_process == [('fake-editor', ['fake-editor', expected])]


def test_an_unset_editor_falls_back_to_nvim(
    sandbox: Sandbox,
    cli: Callable[..., Invocation],
    monkeypatch: pytest.MonkeyPatch,
    never_replace_this_process: list[tuple[str, list[str]]],
) -> None:
    monkeypatch.delenv('EDITOR', raising=False)

    cli('profile', 'edit')

    assert never_replace_this_process[0][0] == 'nvim'


# ─────────────────────────────────────────────────────────────────────────────
# An unresolvable profile, and the stream its reasons land on
# ─────────────────────────────────────────────────────────────────────────────


def test_an_unresolvable_profile_is_an_issue_with_every_reason_printed(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """All of them, not the first. A profile with two faults is fixed in one pass or in two."""
    sandbox.declare(profile={'machine': 'box', 'platform': 'linux', 'brew_casks': ['a'], 'auth': ['gh']})

    ran = cli('profile', 'show', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    assert 'brew_casks' in ran.stderr
    assert 'auth' in ran.stderr


def test_the_reasons_a_profile_cannot_resolve_are_printed_on_one_stream(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """One diagnostic, one stream. Split across both — a `cannot be resolved`
    header on stderr and the reasons under it on stdout — neither half is the whole
    message and the machine channel carries prose.

    No header at all. Every reason names its own subject, so a header would repeat
    the file that is already on each line.
    """
    sandbox.declare(profile={'machine': 'box'})

    ran = cli('profile', 'show', '--json', catch_exceptions=True)

    assert 'platform is required and missing' in ran.stderr
    assert 'platform is required and missing' not in ran.stdout


def test_a_json_run_that_cannot_answer_leaves_stdout_empty(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """stdout is the machine channel and carries the document or nothing.

    A caller that reads stdout and parses it gets a syntax error whose text is the
    real diagnostic — so the failure it reports is "invalid JSON" rather than
    "platform is required and missing". `profile check`
    is the same command family doing it correctly: its findings are the document,
    and its hint goes to stderr.
    """
    sandbox.declare(profile={'machine': 'box'})

    ran = cli('profile', 'show', '--json', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    assert ran.stdout == ''


# ─────────────────────────────────────────────────────────────────────────────
# config show
# ─────────────────────────────────────────────────────────────────────────────

REGISTRY_VARIABLE = 'DOTFILES_REPOS_REGISTRY'


def write_config(sandbox: Sandbox, body: str) -> Path:
    target = sandbox.config / 'dotfiles' / 'config.toml'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body)
    return target


def test_a_machine_that_names_nothing_is_told_every_place_it_could(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The reader is looking at a resolution that found nothing, so the actionable
    fact is the whole set of places it looked."""
    ran = cli('config', 'show', '--json')

    setting = ran.document['settings'][0]
    assert setting['source'] == ''
    assert str(sandbox.env_file) in setting['advice']
    assert str(sandbox.config / 'dotfiles' / 'config.toml') in setting['advice']


def test_the_variable_rung_is_reported_by_the_name_that_answered(
    sandbox: Sandbox, cli: Callable[..., Invocation], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The value alone does not explain itself. A registry named by an export made
    in October reads exactly like one named by the config file."""
    registry = sandbox.root / 'repos.json'
    registry.write_text('{}')
    monkeypatch.setenv(REGISTRY_VARIABLE, str(registry))

    setting = cli('config', 'show', '--json').document['settings'][0]

    assert setting['source'] == f'${REGISTRY_VARIABLE}'
    assert setting['value'] == str(registry)
    assert setting['exists'] is True
    assert setting['advice'] == '', 'advice on a converged row is noise, and reads as a fault where there is none'


def test_the_file_rung_is_reported_by_the_path_of_the_file(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    registry = sandbox.root / 'repos.json'
    registry.write_text('{}')
    config = write_config(sandbox, f'repos_registry = "{registry}"\n')

    document = cli('config', 'show', '--json').document

    assert document['exists'] is True
    assert document['settings'][0]['source'] == str(config)


def test_the_variable_wins_over_the_file(sandbox: Sandbox, cli: Callable[..., Invocation], monkeypatch: pytest.MonkeyPatch) -> None:
    """One answers this invocation and the other answers this machine, so the
    invocation is the higher rung."""
    write_config(sandbox, 'repos_registry = "/from/the/file"\n')
    monkeypatch.setenv(REGISTRY_VARIABLE, '/from/the/variable')

    setting = cli('config', 'show', '--json').document['settings'][0]

    assert setting['value'] == '/from/the/variable'
    assert setting['source'] == f'${REGISTRY_VARIABLE}'


def test_a_declared_path_is_expanded_before_it_is_reported(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The question is what the tool will do, not what somebody typed. `~/dev` is
    an ordinary thing to write in the config file."""
    write_config(sandbox, 'repos_registry = "~/dev/repos.json"\n')

    setting = cli('config', 'show', '--json').document['settings'][0]

    assert setting['value'] == str(sandbox.home / 'dev' / 'repos.json')


def test_a_named_file_that_is_not_there_resolves_and_says_it_is_absent(
    sandbox: Sandbox, cli: Callable[..., Invocation], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answered and present are different questions, and only the second is about
    the filesystem."""
    monkeypatch.setenv(REGISTRY_VARIABLE, str(sandbox.root / 'gone.json'))

    setting = cli('config', 'show', '--json').document['settings'][0]

    assert setting['source'] == f'${REGISTRY_VARIABLE}'
    assert setting['exists'] is False
    assert 'no file there' in cli('config', 'show').stdout


def test_an_empty_variable_reads_as_unset_rather_than_as_the_current_directory(
    sandbox: Sandbox, cli: Callable[..., Invocation], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Path('')` is the current directory and always exists, so a variable exported
    as nothing would resolve a declared file to something present while the machine
    had answered nothing at all."""
    write_config(sandbox, 'repos_registry = "/from/the/file"\n')
    monkeypatch.setenv(REGISTRY_VARIABLE, '')

    setting = cli('config', 'show', '--json').document['settings'][0]

    assert setting['value'] == '/from/the/file'


def test_a_config_file_that_will_not_parse_is_reported_rather_than_read_as_empty(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A file a human hand-edited into invalid TOML must not read as a machine that
    named nothing: the two get opposite advice."""
    write_config(sandbox, 'repos_registry = [[[\n')

    document = cli('config', 'show', '--json').document

    assert document['problem'] != ''
    assert document['settings'][0]['source'] == ''
    assert 'cannot be read' in cli('config', 'show').stdout


def test_an_absent_config_file_is_reported_as_absent_and_not_as_a_problem(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A machine may answer in `~/.env` alone, so no file is an ordinary state."""
    document = cli('config', 'show', '--json').document

    assert document['exists'] is False
    assert document['problem'] == ''
    assert 'not present' in cli('config', 'show').stdout


# ─────────────────────────────────────────────────────────────────────────────
# repo
# ─────────────────────────────────────────────────────────────────────────────


def test_repo_path_prints_the_checkout_and_nothing_else(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A bare line on stdout, because it is read by a pipeline —
    `ifiles upload "$(dotfiles repo path)"`."""
    ran = cli('repo', 'path')

    assert ran.exit_code == ExitCode.CONVERGED
    assert ran.stdout == f'{sandbox.repo}\n'
    assert ran.stderr == ''


def test_repo_show_reports_the_branch_and_the_last_commit(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    git_checkout(sandbox.repo, branch='trunk', subject='the only commit')

    ran = cli('repo', 'show')

    assert '## trunk' in ran.stdout
    assert 'the only commit' in ran.stdout


def test_repo_show_reports_a_dirty_tree_as_dirty(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """`status -sb` rather than a boolean, so what is uncommitted is named."""
    git_checkout(sandbox.repo)
    (sandbox.repo / 'untracked.txt').write_text('scratch\n')

    assert '?? untracked.txt' in cli('repo', 'show').stdout


def test_repo_show_refuses_rather_than_reporting_success_it_did_not_have(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """Exit 0 is the answer "the repo is at this commit on this branch", and on a
    directory that is not a checkout there is no commit, no branch and no repo.

    Printing git's transcript without reading its return code answers 0 with
    `fatal: not a git repository` as the whole output. `manage.update` reads the
    same call's status, so
    the two halves of one module disagreed about whether git refusing mattered.
    """
    ran = cli('repo', 'show', catch_exceptions=True)

    assert ran.exit_code == ExitCode.ISSUE
    assert 'could not read the working tree' in ran.stderr
    assert ran.stdout == ''


# ─────────────────────────────────────────────────────────────────────────────
# The machine-readable contract: every --json shape
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('argv', 'shape'),
    [
        (('profile', 'show', '--json'), dict),
        (('profile', 'requirements', '--json'), list),
        (('profile', 'check', '--json'), list),
        (('tool-sets', 'check', '--json'), list),
        (('config', 'show', '--json'), dict),
    ],
    ids=['profile-show', 'profile-requirements', 'profile-check', 'tool-sets-check', 'config-show'],
)
def test_a_json_leaf_puts_one_parseable_document_on_stdout_and_nothing_beside_it(
    argv: tuple[str, ...], shape: type, sandbox: Sandbox, cli: Callable[..., Invocation]
) -> None:
    """One stray diagnostic on stdout turns the parse into a syntax error rather
    than the warning it was. The whole of stdout parses, so there was nothing
    beside the document."""
    sandbox.declare(packages=TWO_OWNERS, profile=DECLARES_BOTH, flags=REGISTER)

    ran = cli(*argv)

    assert ran.exit_code == ExitCode.CONVERGED
    assert isinstance(ran.document, shape)


PLAN_KEYS = {
    'machine',
    'platform',
    'coordinates',
    'features',
    'tool_sets',
    'overlays',
    'opt_ins',
    'flags',
    'logged_in_clis',
    'check_schedule',
    'items',
}
ITEM_KEYS = {'section', 'provider', 'resource', 'stage', 'name', 'executable', 'evidence_path', 'precondition', 'selector'}
REGISTER_KEYS = {
    'name',
    'kind',
    'path',
    'description',
    'restore',
    'tags',
    'backed_up',
    'consumers',
    'narrowing',
    'requires_values',
    'file_must_exist',
}
FINDING_KEYS = {'section', 'severity', 'message'}
SETTINGS_KEYS = {'config_file', 'exists', 'problem', 'settings', 'remote', 'network', 'schedule'}
SETTING_KEYS = {'name', 'value', 'source', 'exists', 'advice'}
REMOTE_KEYS = {'declared', 'problem', 'root', 'program', 'operations', 'keep_bundles', 'from_table', transport.HOOK_KEY, *transport.FLAGS}
"""The shape of the `remote` block, with the flags read from where they are named.

Spelling them again here would assert that `config show --json` emits the set this
test happens to list, which is the same fact from two places — and the copy that
falls behind fails the run for a setting that is working.
"""


def test_the_resolved_plan_document_carries_the_whole_machine_and_every_item(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """Nothing about an install is decided outside this object, so what it holds is
    what a run will do."""
    sandbox.declare(packages=TWO_OWNERS, profile={**DECLARES_BOTH, 'logged_in_clis': ['gh'], 'nvim_plugins': True}, flags=REGISTER)

    document = cli('profile', 'show', '--json').document

    assert set(document) == PLAN_KEYS
    assert document['features'] == ['nvim_plugins']
    assert document['logged_in_clis'] == ['gh']
    assert document['flags'] == {'ENABLE_THING': 'true', 'ENABLE_OTHER': 'false'}
    assert all(set(item) == ITEM_KEYS for item in document['items'])


def test_the_register_document_carries_every_field_a_rebuild_reads(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    sandbox.declare(flags=REGISTER)

    document = cli('profile', 'requirements', '--json').document

    assert [set(entry) for entry in document] == [REGISTER_KEYS] * len(document)
    assert [entry['kind'] for entry in document] == ['value', 'file', 'file']
    assert document[0]['consumers'] == ['shell/virtualization/wsl/mount.sh']


def test_a_finding_document_carries_the_section_the_reader_has_to_open_next(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    sandbox.declare(packages=TWO_OWNERS, profile={'machine': 'box', 'platform': 'linux', 'go_tools': ['ghost']})

    document = cli('profile', 'check', '--json', catch_exceptions=True).document

    assert [set(finding) for finding in document] == [FINDING_KEYS]
    assert document[0]['severity'] == 'error'


def test_the_settings_document_carries_the_file_and_every_rung_s_answer(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    document = cli('config', 'show', '--json').document

    assert set(document) == SETTINGS_KEYS
    assert document['config_file'] == str(sandbox.config / 'dotfiles' / 'config.toml')
    assert set(document['remote']) == REMOTE_KEYS
    assert document['remote']['declared'] is False
    # Every entry rather than a fixed list of them: the shape is the contract and
    # the count is whatever SHARED_PATHS currently holds.
    assert document['settings']
    assert all(set(entry) == SETTING_KEYS for entry in document['settings'])
    # A sandbox names no schedule, and off is what a machine that names none gets.
    assert document['schedule'] == {
        'enabled': False,
        'setting': 'schedule.enabled',
        'source': 'this tool’s default',
        'profile_problem': '',
    }


def test_the_settings_document_names_a_profile_that_declines_the_schedule(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """The config turns the timer on, so a `show` printing the config's answer would
    report a timer this machine declines."""
    sandbox.declare(profile={**MINIMAL_PROFILE, 'check_schedule': False})
    write_config(sandbox, '[schedule]\nenabled = true\n')

    schedule = cli('config', 'show', '--json').document['schedule']

    assert schedule['enabled'] is False
    assert schedule['setting'] == 'check_schedule'
    assert schedule['source'] == paths.under_home(sandbox.profile_path)


@pytest.mark.parametrize('profile_present', [True, False], ids=['profile-silent', 'no-profile'])
def test_the_settings_document_names_the_config_where_no_profile_answers(
    sandbox: Sandbox, cli: Callable[..., Invocation], profile_present: bool
) -> None:
    config = write_config(sandbox, '[schedule]\nenabled = true\n')
    if not profile_present:
        sandbox.profile_path.unlink()

    schedule = cli('config', 'show', '--json').document['schedule']

    assert schedule == {'enabled': True, 'setting': 'schedule.enabled', 'source': paths.under_home(config), 'profile_problem': ''}
