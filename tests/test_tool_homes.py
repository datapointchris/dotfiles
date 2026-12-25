from pathlib import Path

import pytest

from dotfiles import engine
from dotfiles import reconcile
from dotfiles import tool_homes
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.plan import Stage
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

CONF = Path(__file__).parents[1] / 'configs' / 'common' / '.config' / 'environment.d' / 'tool-homes.conf'


def test_the_conf_systemd_and_the_shells_read_sets_what_the_engine_hands_its_children() -> None:
    lines = [line for line in CONF.read_text().splitlines() if line and not line.startswith('#')]
    declared = dict(line.replace('${HOME}', '/h').split('=', 1) for line in lines)

    assert declared == tool_homes.environment(Path('/h'))


def test_an_apply_moves_each_old_home_and_links_it_until_the_box_boots_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for kept in ('go/bin/gopls', '.kube/cache/discovery', '.docker/buildx/current', '.atuin/data/history.db'):
        (tmp_path / kept).parent.mkdir(parents=True)
        (tmp_path / kept).touch()
    (tmp_path / '.cache' / 'kube').mkdir(parents=True)
    (tmp_path / '.config' / 'docker').mkdir(parents=True)
    (tmp_path / '.config' / 'atuin').mkdir(parents=True)

    first = {moved.left.name: moved.done for moved in tool_homes.move_into_place(tmp_path)}

    assert first == {'go': True, 'cache': True, '.docker': False, 'data': True, '.atuin': False}, (
        'a docker config beside the new one is a person to ask'
    )
    assert (tmp_path / 'go' / 'bin' / 'gopls').resolve() == tmp_path / '.local' / 'share' / 'go' / 'bin' / 'gopls'
    assert (tmp_path / '.kube' / 'cache').resolve() == tmp_path / '.cache' / 'kube'
    assert (tmp_path / '.atuin' / 'data' / 'history.db').resolve() == tmp_path / '.local' / 'share' / 'atuin' / 'history.db'
    assert [moved.left.name for moved in tool_homes.move_into_place(tmp_path)] == ['.docker', '.atuin'], 'a link the move left says nothing'
    assert tool_homes.retire_links(tmp_path) == [], 'a link made since the boot stays'

    monkeypatch.setattr(tool_homes, 'booted_at', lambda: float('inf'))
    tool_homes.retire_links(tmp_path)

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ['.cache', '.config', '.docker', '.local']


def test_a_box_that_cannot_make_a_link_keeps_each_home_where_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / '.cargo' / 'bin').mkdir(parents=True)
    (tmp_path / '.bash_history').touch()

    def refused(self: Path, target: Path) -> None:
        raise OSError(1314, 'A required privilege is not held by the client')

    monkeypatch.setattr(Path, 'symlink_to', refused)
    moved = tool_homes.move_into_place(tmp_path)

    assert [row.done for row in moved] == [False, False], 'each row is reported, and the apply goes on'
    assert (tmp_path / '.cargo' / 'bin').is_dir() and (tmp_path / '.bash_history').is_file()
    assert not (tmp_path / '.local' / 'share' / 'cargo').exists()


def failed(item: str, resource: str, status: OutcomeStatus = OutcomeStatus.FAILED) -> Event:
    change = Change(resource, Stage.TOOLS, item, Verdict.MISSING, repair=Repair.AUTOMATIC)
    return Event(resource, Outcome(change, status))


@pytest.mark.parametrize(
    ('selection', 'events', 'retires'),
    [
        pytest.param(engine.Selection.everything(), [], True, id='a whole apply'),
        pytest.param(engine.Selection.excluding(['system']), [], False, id='an apply that leaves the units as they are'),
        pytest.param(engine.Selection.excluding(['toolchains/go-toolchain']), [], False, id='an apply that leaves the go env file'),
        pytest.param(engine.Selection.of('symlinks'), [], False, id='symlinks alone'),
        pytest.param(engine.Selection.everything(), [Event('system', Refusal('could not read'))], False, id='units nothing could examine'),
        pytest.param(engine.Selection.everything(), [failed('~/.zshenv', 'symlinks', OutcomeStatus.REFUSED)], False, id='a deploy refused'),
        pytest.param(engine.Selection.everything(), [failed('user-timer/update-check', 'system')], False, id='a unit that failed'),
        pytest.param(engine.Selection.everything(), [failed('system-package/ffmpeg', 'packages')], True, id='a package that failed'),
    ],
)
def test_only_a_walk_that_wrote_every_file_naming_a_tool_home_retires_the_links(
    selection: engine.Selection, events: list[Event], retires: bool
) -> None:
    assert reconcile.retires_the_links(selection, frozenset(), events) is retires
