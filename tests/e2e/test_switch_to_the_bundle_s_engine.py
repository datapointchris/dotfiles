"""A box behind a managed network switches from its editable clone to the engine and base its bundle carries.

Each box starts where such a box stands when the release reaches its clone:
dotfiles installed editable out of `~/dotfiles`, `MACHINE` exported from `~/.env`,
no profile, no gh login, and a clone whose remote this network never reaches. The
`.zshenv` such a box deployed exports `DOTFILES_DIR=~/dotfiles` in every shell, so
every command here exports it too, after the clone is gone as well as before.

Two boxes, because the switch consumes the clone. The first asks the builder for
its bundle over the shelf, and its clean clone is removed. The second stages a
bundle carried across by hand, and its dirty clone moves aside.
"""

from __future__ import annotations

import concurrent.futures
import re
import shlex
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import exchange
import pytest
import yaml
from harness import UNDER_TEST
from harness import Environment
from harness import Machine
from harness import container_name
from harness import docker
from harness import start

pytestmark = pytest.mark.docker

WORK_BOX = Environment(
    name='work-box',
    image=exchange.BUILDER.image,
    user='testuser',
    home='/home/testuser',
    machine='wsl-work-workstation',
    build_image=exchange.BUILDER.build_image,
)

SHELL = 'export COLUMNS=400 DOTFILES_DIR="$HOME/dotfiles"; '
"""What that box's shell exports before the release, and a width that keeps a printed step on one line."""

ENTRY = 'fzf'
"""The one entry each bundle carries, so a build downloads one release asset."""

SKIPPED = ' '.join(
    f'--skip {resource}' for resource in ('system', 'toolchains', 'packages', 'plugins', 'auth', 'credentials', 'identity', 'env')
)
"""Every resource but `symlinks`, which is what links `~` into a generation and ends in the clone's removal."""

ENV_FILE = (
    f'export MACHINE={WORK_BOX.machine}\n'
    'export WINDOWS_USER=testuser\n'
    'export WINDOWS_DOMAIN=EXAMPLE\n'
    'export REPOS_REGISTRY=~/.config/repos.json\n'
)
"""The box's `~/.env` before the release: the retired `MACHINE`, and the values its templates read."""

PRINTED_STEP = re.compile(r'git -C \S+ show \S+ \| dotfiles profile init --from-manifest - --local-overlay-from [0-9a-f]+')

BASE = '$HOME/.local/share/dotfiles/base'


def before_the_release() -> str:
    """The last commit of this checkout's history that holds the manifests."""
    named = subprocess.run(
        ['git', '-C', str(UNDER_TEST), 'rev-list', '-1', 'HEAD', '--', 'install/manifests'], capture_output=True, text=True, check=True
    ).stdout.strip()
    return f'{named}^'


def clone_at_the_release(box: Machine) -> None:
    """A clone that held the manifests one commit ago and holds this branch now, its remote out of reach.

    The remote-tracking ref stands where a clone's last fetch left it, so nothing in
    it is unpushed. The host never reaches `.invalid`, and nothing here fetches.
    """
    home = box.environment.home
    with tempfile.TemporaryDirectory() as workspace:
        archive = Path(workspace) / 'before.tar'
        subprocess.run(['git', '-C', str(UNDER_TEST), 'archive', '--format=tar', '-o', str(archive), before_the_release()], check=True)
        docker('cp', str(archive), f'{box.container}:{home}/before.tar', check=True)
    identity = '-c user.name=e2e -c user.email=e2e@example.invalid'
    box.exec(
        f'rm -rf {home}/dotfiles && mkdir -p {home}/dotfiles && tar -xf {home}/before.tar -C {home}/dotfiles && '
        f'rm {home}/before.tar && chown -R {box.environment.user} {home}/dotfiles',
        user='root',
        check=True,
    )
    exchange.ran(box, f'cd {home}/dotfiles && git init -q -b main && git add -A && git {identity} commit -qm "before the release"')
    box.exec(
        f'cd {home}/dotfiles && find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {{}} + && shopt -s dotglob && '
        'for item in /dotfiles-src/*; do [ "$(basename "$item")" = .git ] && continue; cp -rp "$item" .; done && '
        f'chown -R {box.environment.user} {home}/dotfiles',
        user='root',
        check=True,
    )
    exchange.ran(
        box,
        f'cd {home}/dotfiles && git add -A && git {identity} commit -qm "the release" && '
        'git remote add origin https://github.invalid/dotfiles.git && git update-ref refs/remotes/origin/main HEAD',
    )


@pytest.fixture
def work_box(builder: Machine) -> Iterator[Machine]:
    """A box behind a managed network as the release finds it, on the builder's docker network."""
    name = container_name('switch', WORK_BOX.name)
    docker('rm', '-f', name)
    start(WORK_BOX, name)
    exchange.join(name)
    box = Machine(environment=WORK_BOX, container=name)
    try:
        clone_at_the_release(box)
        exchange.install_uv(box)
        exchange.ran(box, 'uv tool install --editable "$HOME/dotfiles"')
        exchange.ran(box, f'printf %s {shlex.quote(ENV_FILE)} > "$HOME/.env"')
        yield box
    finally:
        docker('rm', '-f', name)


def write_the_profile(box: Machine) -> None:
    """Run the step the release's refusal prints, then drop the export as its advice says."""
    refused = box.exec(SHELL + 'dotfiles plan')
    assert refused.returncode == 2, refused.stderr[-3000:]
    step = PRINTED_STEP.search(' '.join(refused.stderr.split()))
    assert step, refused.stderr[-3000:]
    exchange.ran(box, SHELL + step.group(0))
    exchange.ran(box, 'perl -i -ne \'print unless /^export MACHINE=/\' "$HOME/.env"')


def switch(box: Machine) -> subprocess.CompletedProcess[str]:
    switched = box.exec(SHELL + f'dotfiles apply --offline --remove-clone {SKIPPED}')
    assert switched.returncode == 0, switched.stderr[-4000:]
    return switched


def runs_the_bundle_s_engine_over_its_base(box: Machine) -> None:
    stamp = box.read(f'cat {BASE}/.built-from')
    assert stamp, 'the switch left no base'
    assert box.read(SHELL + 'dotfiles --version').endswith(f'@ {stamp[:8]}')
    assert box.read('readlink -f "$HOME/.config/git/common.gitconfig"').startswith(
        f'{box.environment.home}/.local/share/dotfiles/generations/'
    )
    assert box.exec(SHELL + 'dotfiles symlinks check').returncode == 0


def test_work_box_switches_from_its_bundle_with_no_git(builder: Machine, work_box: Machine) -> None:
    """The request carries the profile, the builder runs `bundle create --profile`, and one apply switches the box."""
    box, home = work_box, work_box.environment.home
    write_the_profile(box)

    # The box's own answers keep their schedule and network tables, and the shelf replaces its file server.
    exchange.authorize(box, builder)
    exchange.declare_transport(box, builder)
    overlay_config = f'{home}/.config/dotfiles/local-overlay/configs/common/.config/dotfiles/config.toml'
    shelf = f'{home}/.config/dotfiles/config.toml'
    exchange.ran(box, f"{{ sed '/^\\[remote\\]/,$d' {overlay_config}; cat {shelf}; }} > {overlay_config}.new")
    exchange.ran(box, f'mv {overlay_config}.new {overlay_config} && rm {shelf}')
    exchange.ran(box, SHELL + 'dotfiles symlinks apply')

    requests = f'{exchange.SHELF_ROOT}/requests/{WORK_BOX.machine}'

    def listed() -> set[str]:
        return set(builder.read(f'{exchange.TRANSPORT} list {requests} 2>/dev/null').split())

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        requested = pool.submit(box.exec, SHELL + f'dotfiles bundle request --entry {ENTRY}')
        deadline = time.monotonic() + 300
        while not listed():
            assert not requested.done(), requested.result().stderr[-3000:]
            assert time.monotonic() < deadline, f'no request reached {requests}'
            time.sleep(2)
        served = builder.exec(f'cd {builder.environment.home}/dotfiles && uv run dotfiles bundle serve --once')
        answered = requested.result(timeout=900)
    assert served.returncode == 0, served.stderr[-3000:]
    assert answered.returncode == 0, answered.stderr[-3000:]

    switch(box)

    runs_the_bundle_s_engine_over_its_base(box)
    assert not box.succeeds(f'test -e {home}/dotfiles')
    assert not box.succeeds(f'compgen -G "{home}/dotfiles-moved-aside-*"')
    assert box.read(f'cat {home}/.config/dotfiles/config.toml') == box.read(f'cat {overlay_config}')
    assert box.read('git config --global --includes --get user.email') == ''
    assert box.read("git config --global --includes --get-regexp '^credential'") == ''


def test_a_dirty_clone_moves_aside_and_the_switch_names_where(builder: Machine, work_box: Machine) -> None:
    """The edit nobody committed survives, in the directory the switch names."""
    box, home = work_box, work_box.environment.home
    write_the_profile(box)

    profile = yaml.safe_load(box.read(f'cat {home}/.config/dotfiles/profile.yml'))
    profile.pop('overlays', None)
    target = f'{builder.environment.home}/target-profiles/{WORK_BOX.machine}.yml'
    builder.exec(f'mkdir -p "$(dirname {target})" && printf %s {shlex.quote(yaml.safe_dump(profile))} > {target}', check=True)
    built = exchange.ran(
        builder,
        f'cd {builder.environment.home}/dotfiles && '
        f'uv run dotfiles bundle create --profile {target} --arch x86_64 --entry {ENTRY} --print-path',
    ).splitlines()[-1]
    carried = exchange.carry(builder, box, built)
    exchange.ran(box, SHELL + f'dotfiles bundle stage {carried}')

    exchange.ran(box, f'printf "an edit nobody committed\\n" >> {home}/dotfiles/README.md')
    switched = switch(box)

    runs_the_bundle_s_engine_over_its_base(box)
    assert not box.succeeds(f'test -e {home}/dotfiles')
    aside = box.read(f'compgen -G "{home}/dotfiles-moved-aside-*"').splitlines()
    assert len(aside) == 1, aside
    assert box.read(f'tail -n 1 {aside[0]}/README.md') == 'an edit nobody committed'
    assert f'~/{Path(aside[0]).name}' in ' '.join(switched.stderr.split())
