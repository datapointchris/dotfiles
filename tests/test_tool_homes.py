from pathlib import Path

import pytest

from dotfiles import engine
from dotfiles import reconcile
from dotfiles import tool_homes

CONF = Path(__file__).parents[1] / 'configs' / 'common' / '.config' / 'environment.d' / 'tool-homes.conf'


def test_the_conf_systemd_and_the_shells_read_sets_what_the_engine_hands_its_children() -> None:
    lines = [line for line in CONF.read_text().splitlines() if line and not line.startswith('#')]
    declared = dict(line.replace('${HOME}', '/h').split('=', 1) for line in lines)

    assert declared == tool_homes.environment(Path('/h'))


def test_an_apply_moves_each_old_home_and_links_it_until_the_box_boots_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for kept in ('go/bin/fleet', '.kube/cache/discovery', '.docker/buildx/current'):
        (tmp_path / kept).parent.mkdir(parents=True)
        (tmp_path / kept).touch()
    (tmp_path / '.cache' / 'kube').mkdir(parents=True)
    (tmp_path / '.config' / 'docker').mkdir(parents=True)

    first = {moved.left.name: moved.done for moved in tool_homes.move_into_place(tmp_path)}

    assert first == {'go': True, 'cache': True, '.docker': False}, 'a docker config beside the new one is a person to ask'
    assert (tmp_path / 'go' / 'bin' / 'fleet').resolve() == tmp_path / '.local' / 'share' / 'go' / 'bin' / 'fleet'
    assert (tmp_path / '.kube' / 'cache').resolve() == tmp_path / '.cache' / 'kube'
    assert [moved.left.name for moved in tool_homes.move_into_place(tmp_path)] == ['.docker'], 'a link the move left says nothing'
    assert tool_homes.retire_links(tmp_path) == [], 'a link made since the boot stays'

    monkeypatch.setattr(tool_homes, 'booted_at', lambda: float('inf'))
    tool_homes.retire_links(tmp_path)

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ['.cache', '.config', '.docker', '.local']


@pytest.mark.parametrize(
    ('selection', 'retires'),
    [
        pytest.param(engine.Selection.everything(), True, id='a whole apply'),
        pytest.param(engine.Selection.excluding(['system']), False, id='an apply that leaves the units as they are'),
        pytest.param(engine.Selection.of('symlinks'), False, id='symlinks alone'),
    ],
)
def test_only_a_walk_that_rewrites_every_unit_and_the_go_env_file_retires_the_links(selection: engine.Selection, retires: bool) -> None:
    assert reconcile.rewrites_every_tool_home_reader(selection, frozenset()) is retires
