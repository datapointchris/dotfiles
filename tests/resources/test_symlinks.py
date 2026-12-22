"""Deploying base into `$HOME` through one generation, as `check`, `plan` and `apply` see it.

Every test builds a whole synthetic world — a repo tree and a home — and points a
Session at both. `home` and `repo` are real fields on Session rather than patched
globals, so these exercise the same code a machine runs. The generations land
under `$XDG_DATA_HOME`, which the suite roots in a temp directory.

`tests/generations/` holds the stacking of overlays, drift, the lock and
rollback. These are the resource's half: which targets base deploys, what a box
that has never applied is told, and what apply leaves in `~`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from dotfiles import deploy
from dotfiles import generations
from dotfiles.privilege import Privilege
from dotfiles.refusal import Refusal
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.resources import symlinks
from dotfiles.session import Session


@pytest.fixture
def home(tmp_path: Path) -> Path:
    target = tmp_path / 'home'
    target.mkdir()
    return target


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / 'repo'
    (root / 'install').mkdir(parents=True)
    (root / 'install' / 'packages.yml').write_text('{}')
    (root / 'install' / 'flags.yml').write_text('{}')
    (root / 'profile.yml').write_text('schema_version: 1\nmachine: box\nplatform: linux\n')
    (root / 'pyproject.toml').write_text('[project.scripts]\ndotfiles = "dotfiles.main:app"\n')
    return root


@pytest.fixture
def session(repo: Path, home: Path) -> Session:
    return Session(profile_path=repo / 'profile.yml', repo=repo, home=home)


@pytest.fixture
def copying(repo: Path, home: Path) -> Session:
    """A box that deploys by copy, on the same coordinates as `box`, so the only difference is the mechanism."""
    (repo / 'profile.yml').write_text('schema_version: 1\nmachine: copybox\nplatform: linux\ndeploy_by_copy: true\n')
    return Session(profile_path=repo / 'profile.yml', repo=repo, home=home)


def declare(repo: Path, relative: str, content: str = 'config\n') -> Path:
    """Put a file in the repo, in whichever directory the path names."""
    source = repo / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(content)
    return source


def deployed(session: Session) -> set[Path]:
    return {session.home / target for target in symlinks.RESOURCE.observe(session, session.plan).deployed}


def changes(session: Session) -> tuple:
    return symlinks.RESOURCE.diff(session.plan, symlinks.RESOURCE.observe(session, session.plan))


def apply(session: Session) -> list:
    """Run the same two halves the CLI runs, and return the outcomes.

    The `Privilege` is never authorized, which is the state that refuses: nothing
    a symlink pass does needs root.
    """
    actionable = [change for change in changes(session) if change.actionable]
    return symlinks.SymlinksResource().perform_batch(session, actionable, Privilege()) if actionable else []


def through_current(home: Path, target: str) -> str:
    return str(generations.default_root() / generations.CURRENT / generations.HOME / target)


# ─────────────────────────────────────────────────────────────────────────────
# What base deploys
# ─────────────────────────────────────────────────────────────────────────────


def test_every_tree_is_deployed_to_its_own_destination(session: Session, repo: Path, home: Path) -> None:
    declare(repo, 'configs/common/.config/tmux/tmux.conf')
    declare(repo, 'shell/common/functions.sh')
    declare(repo, 'apps/common/notes')

    assert deployed(session) == {home / '.config/tmux/tmux.conf', home / '.local/shell/functions.sh', home / '.local/bin/notes'}


def test_a_configs_variant_flattens_and_a_shell_layer_keeps_its_axis(session: Session, repo: Path, home: Path) -> None:
    """A config lands where the program reading it looks; a shell layer is read
    only by `.zshrc`, which walks the axis directories by name. Only the variant
    this box's coordinates select arrives."""
    declare(repo, 'configs/virtualization/none/.config/foo/foo.conf')
    declare(repo, 'configs/pkg/pacman/.config/pacman/makepkg.conf')
    declare(repo, 'shell/pkg/apt/apt.sh')

    assert deployed(session) == {home / '.config/foo/foo.conf', home / '.local/shell/pkg/apt/apt.sh'}


def test_an_excluded_path_and_a_console_script_s_name_are_never_deployed(session: Session, repo: Path, home: Path) -> None:
    """A name `[project.scripts]` declares competes for one path in `~/.local/bin`,
    and linking over it would replace the executable that is running. Outside the
    apps tree the same name arrives somewhere else, so it deploys."""
    declare(repo, 'configs/common/.config/tmux/tmux.conf')
    declare(repo, 'configs/common/.config/tmux/plugins/tpm/tpm')
    declare(repo, 'configs/common/.DS_Store')
    declare(repo, 'apps/common/dotfiles')
    declare(repo, 'shell/common/dotfiles')

    assert deployed(session) == {home / '.config/tmux/tmux.conf', home / '.local/shell/dotfiles'}


def test_a_program_s_config_deploys_only_where_the_plan_installs_the_program(repo: Path, home: Path) -> None:
    """A catalog row's `config:` paths are withheld wherever no row of the plan installs that program."""
    (repo / 'install' / 'packages.yml').write_text(
        yaml.safe_dump({'go_tools': [{'name': 'task', 'package': 'github.com/go-task/task/v3/cmd/task', 'config': ['.config/task']}]})
    )
    declare(repo, 'configs/common/.config/task/taskrc')
    declare(repo, 'configs/common/.config/tmux/tmux.conf')
    without = Session(profile_path=repo / 'profile.yml', repo=repo, home=home)

    assert deployed(without) == {home / '.config/tmux/tmux.conf'}

    (repo / 'profile.yml').write_text('schema_version: 1\nmachine: box\nplatform: linux\ngo_tools: [task]\n')
    named = Session(profile_path=repo / 'profile.yml', repo=repo, home=home)

    assert deployed(named) == {home / '.config/tmux/tmux.conf', home / '.config/task/taskrc'}


# ─────────────────────────────────────────────────────────────────────────────
# What check reports, and what apply leaves
# ─────────────────────────────────────────────────────────────────────────────


def test_a_box_that_never_applied_has_one_generation_to_write_and_none_after(session: Session, repo: Path, home: Path) -> None:
    declare(repo, 'configs/common/.config/tmux/tmux.conf', 'set -g mouse on\n')

    found = changes(session)
    outcomes = apply(session)

    assert [(change.item, change.verdict, change.repair) for change in found] == [
        (symlinks.GENERATION_ITEM, Verdict.STALE, Repair.AUTOMATIC)
    ]
    assert [outcome.status for outcome in outcomes] == [OutcomeStatus.DONE]
    link = home / '.config/tmux/tmux.conf'
    assert os.readlink(link) == through_current(home, '.config/tmux/tmux.conf')
    assert link.read_text() == 'set -g mouse on\n'
    assert changes(session) == ()


def test_a_hand_written_file_at_a_target_is_refused_until_forced(session: Session, repo: Path, home: Path) -> None:
    """A file this repo never placed is a person's, so replacing it takes `--force`."""
    declare(repo, 'configs/common/.config/tmux/tmux.conf', 'ours\n')
    target = home / '.config/tmux/tmux.conf'
    target.parent.mkdir(parents=True)
    target.write_text('theirs\n')

    found = [change for change in changes(session) if change.item != symlinks.GENERATION_ITEM]

    assert [(change.verdict, change.repair, change.advice) for change in found] == [
        (Verdict.STALE, Repair.BY_HAND, symlinks.FOREIGN_ADVICE)
    ]
    apply(session)
    assert target.read_text() == 'theirs\n'

    apply(Session(profile_path=repo / 'profile.yml', repo=repo, home=home, force=True))

    assert target.read_text() == 'ours\n'


def test_a_link_an_older_engine_left_into_base_at_a_removed_file_is_pruned(session: Session, repo: Path, home: Path) -> None:
    """An engine before generations linked `~` straight into base, so a file removed since leaves a broken link no record names."""
    declare(repo, 'configs/common/.config/tmux/tmux.conf')
    orphan = home / '.config/gone/gone.conf'
    orphan.parent.mkdir(parents=True)
    orphan.symlink_to(repo / 'configs/common/.config/gone/gone.conf')

    found = [change for change in changes(session) if change.item == str(orphan)]
    apply(session)

    assert [(change.verdict, change.repair) for change in found] == [(Verdict.STALE, Repair.AUTOMATIC)]
    assert not orphan.is_symlink()


def test_a_copy_box_holds_regular_files_with_the_source_mode_and_reads_an_edit_as_drift(copying: Session, repo: Path, home: Path) -> None:
    script = declare(repo, 'apps/common/notes', '#!/bin/sh\n')
    script.chmod(0o755)

    apply(copying)
    copied = home / '.local/bin/notes'

    assert not copied.is_symlink()
    assert copied.read_text() == '#!/bin/sh\n'
    assert copied.stat().st_mode & 0o777 == 0o755
    assert symlinks.RESOURCE.observe(copying, copying.plan).summary == '1 of 1 copies in place, from 1 tree'

    copied.write_text('#!/bin/sh\necho edited\n')
    found = [change for change in changes(copying) if change.item != symlinks.GENERATION_ITEM]

    assert [(change.verdict, change.repair, change.advice) for change in found] == [(Verdict.STALE, Repair.BY_HAND, symlinks.DRIFT_ADVICE)]


# ─────────────────────────────────────────────────────────────────────────────
# Templates: rendered into the generation with this box's value
# ─────────────────────────────────────────────────────────────────────────────

APP_TEMPLATE = 'configs/common/.config/app/app.toml.tmpl'
TEMPLATE_TEXT = 'server = "${APP_SERVER}"\n'


def answer(session: Session, value: str) -> None:
    """Write the value into `~/.env`, the way a person answers a required one."""
    session.env_file.write_text(f'export APP_SERVER="{value}"\n')


def test_a_template_lands_without_its_suffix_holding_this_box_s_value(session: Session, repo: Path, home: Path) -> None:
    declare(repo, APP_TEMPLATE, TEMPLATE_TEXT)
    answer(session, 'http://inside:8888')

    apply(session)

    assert (home / '.config/app/app.toml').read_text() == 'server = "http://inside:8888"\n'
    assert changes(session) == ()

    answer(session, 'http://moved:9999')
    apply(session)

    assert (home / '.config/app/app.toml').read_text() == 'server = "http://moved:9999"\n'


def test_a_value_only_in_this_process_s_environment_refuses_the_stack(
    session: Session, repo: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A variable exported in the shell running `apply` is gone in the next
    process, and `~/.env` still says nothing, so nothing past it is measured."""
    declare(repo, APP_TEMPLATE, TEMPLATE_TEXT)
    monkeypatch.setenv('APP_SERVER', 'http://ambient:1')

    with pytest.raises(Refusal, match='APP_SERVER'):
        changes(session)
    assert not (home / '.config/app/app.toml').exists()


def test_a_shared_path_renders_as_its_config_names_it_rather_than_as_the_shell_export(
    session: Session, repo: Path, home: Path, no_ambient_answer: Path
) -> None:
    """`~/.env` carries `$HOME/repos.json`, which a program reading the file cannot open."""
    declare(repo, APP_TEMPLATE, 'repos_registry: "${REPOS_REGISTRY}"\n')
    config = no_ambient_answer / 'dotfiles' / 'config.toml'
    config.parent.mkdir(parents=True)
    config.write_text('repos_registry = "~/repos.json"\n')
    session.env_file.write_text('export REPOS_REGISTRY="${REPOS_REGISTRY:-$HOME/repos.json}"\n')

    apply(session)

    assert (home / '.config/app/app.toml').read_text() == 'repos_registry: "~/repos.json"\n'


def test_a_first_apply_fills_a_shared_path_from_the_config_it_is_about_to_link(
    session: Session, repo: Path, home: Path, no_ambient_answer: Path
) -> None:
    """A fresh box has no deployed `config.toml` until this stage links one. Read
    only from home, the registry was unset, and the whole stage refused on the
    template, so the config that names the registry never landed either."""
    declare(repo, APP_TEMPLATE, 'repos_registry: "${REPOS_REGISTRY}"\n')
    declare(repo, f'configs/common/{symlinks.CONFIG_TARGET}', 'repos_registry = "~/repos.json"\n')

    apply(session)

    assert (home / '.config/app/app.toml').read_text() == 'repos_registry: "~/repos.json"\n'
    assert (home / symlinks.CONFIG_TARGET).is_file()


# ─────────────────────────────────────────────────────────────────────────────
# Unlinking: what the generation placed goes, and nothing else
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize('mechanism', ['session', 'copying'])
def test_unlinking_removes_what_the_generation_placed_and_names_what_it_did_not(
    mechanism: str, request: pytest.FixtureRequest, repo: Path, home: Path
) -> None:
    box: Session = request.getfixturevalue(mechanism)
    declare(repo, 'configs/common/.config/tmux/tmux.conf')
    declare(repo, 'configs/common/.config/git/config')
    apply(box)
    replaced = home / '.config/git/config'
    replaced.unlink()
    replaced.write_text('[user]\n')

    whole = deploy.unlink(box)

    assert not whole
    assert not (home / '.config/tmux').exists()
    assert replaced.read_text() == '[user]\n'
