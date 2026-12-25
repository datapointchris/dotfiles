"""Two containers and the bundle service between them, so the host never runs the code.

`BUILDER` has a network and builds. The offline environment has GitHub
blackholed and installs. Neither is the host, and the host only drives docker.

**The builder runs the reference bundle service, and each pod it starts is a real
`dotfiles bundle serve`.** `tests/reference_bundle_service.py` verifies every
signature and derives each state as the protocol's table does, so a box's
`bundle request` and an apply that asks run the whole exchange: the signed POST,
the held polls, the build, the archive and the confirm.

The offline container reaching the builder while GitHub stays blocked is not a
compromise in the model. It is the arrangement being rehearsed: a machine on a
managed network reaches an internal service and cannot reach GitHub, and
`firewalled` blackholes hosts by name rather than cutting the network.
"""

from __future__ import annotations

import secrets
import shlex
import tempfile
import time
from pathlib import Path

import yaml

from e2e.harness import DESK
from e2e.harness import DOCKER_DIR
from e2e.harness import Environment
from e2e.harness import Machine
from e2e.harness import container_name
from e2e.harness import docker
from e2e.harness import exec_script
from e2e.harness import profile_document

NETWORK = 'dotfiles-e2e-exchange'
"""The docker network both containers join, so each resolves the other by name."""

SERVICE_PORT = 8443
BASE = '/api/v1/bundle-requests'
SIGNERS = '/srv/bundle-service-signers'
"""The builder's signers directory, one secret file per machine, as the service mounts one."""

SERVICE_LOG = '/tmp/reference-bundle-service.log'
SECRET = secrets.token_hex(32)
"""The secret every machine in this session signs with, minted per session so none is in the repo."""

BUILDER = Environment(
    name='builder',
    image='dotfiles-test-base:ubuntu-26.04',
    user='testuser',
    home='/home/testuser',
    machine='wsl-work-workstation',
    profile={'platform': 'wsl', **DESK},
    build_image=('bash', str(DOCKER_DIR / 'build-base.sh')),
)
"""The machine with a network, building for the machine without one.

Its machine and profile are the *target's*, without the local overlay, because a
bundle is built against what the request names. The same profile lets the builder
play the box's half against its own service, which `test_exchange.py` does in
minutes. Not firewalled, and that is the whole point of it: `bundle create`
resolves every upstream version and downloads every asset, which is what the
offline box cannot do for itself.
"""

REPO_CLI = 'cd "$HOME/dotfiles" && uv run dotfiles'
"""How the builder runs dotfiles: from its repo copy, because it installs nothing."""


def ensure_network() -> None:
    """The docker network, created once and reused.

    `docker network create` fails where it exists, and that failure is not a
    problem to report — a network left by an earlier session is the one wanted.
    """
    if docker('network', 'inspect', NETWORK).returncode != 0:
        docker('network', 'create', NETWORK)


def remove_network() -> None:
    """Removed only when nothing is attached, which docker enforces for us."""
    docker('network', 'rm', NETWORK)


def join(name: str) -> None:
    """Attach a running container to the exchange network.

    Separate from `start` so a container created before this existed, or reused
    across sessions with `--reuse`, still gets connected. Docker refuses a second
    connect, and that refusal is the idempotence.
    """
    docker('network', 'connect', NETWORK, name)


def builder_name(purpose: str) -> str:
    return container_name(purpose, BUILDER.name)


def install_uv(builder: Machine) -> None:
    """Put uv on the builder, which the base image strips on purpose.

    That image removes it so the runtime install proves the bootstrap installs uv
    itself, and a uv already on PATH makes that assertion vacuous. The builder
    never runs the bootstrap and never installs anything, so it needs uv supplied
    rather than earned.
    """
    if builder.succeeds('command -v uv'):
        return
    builder.exec(
        'curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=$HOME/.local/bin UV_NO_MODIFY_PATH=1 sh',
        check=True,
    )


def serve_bundle_requests(builder: Machine) -> None:
    """Start the reference bundle service in the builder, detached, and wait for it to answer.

    Its first `uv run` syncs the repo copy's environment, which is the slow part.
    A kept builder already serving is left as it is.
    """
    user, home = builder.environment.user, builder.environment.home
    builder.exec(f'mkdir -p {SIGNERS} && chown {user} {SIGNERS}', user='root', check=True)
    answering = f'curl -s -o /dev/null http://127.0.0.1:{SERVICE_PORT}/'
    if builder.succeeds(answering):
        return
    command = (
        f'cd {home}/dotfiles && uv run python tests/reference_bundle_service.py '
        f'--listen 0.0.0.0:{SERVICE_PORT} --signers {SIGNERS} > {SERVICE_LOG} 2>&1'
    )
    docker('exec', '-d', '--user', user, '--env', f'HOME={home}', builder.container, 'bash', '-c', exec_script(command, home), check=True)
    deadline = time.monotonic() + 300
    while not builder.succeeds(answering):
        assert time.monotonic() < deadline, f'the reference bundle service never answered: {builder.read(f"tail -40 {SERVICE_LOG}")}'
        time.sleep(2)


def service_url(builder: Machine) -> str:
    return f'http://{builder.container}:{SERVICE_PORT}{BASE}'


def service_table(builder: Machine, *, requesting: bool = False) -> str:
    """The `[bundle_service]` table a box declares to ask the builder."""
    return f'[bundle_service]\nurl = "{service_url(builder)}"\nrequest_bundle_when_blocked_items_are_behind = {str(requesting).lower()}\n'


def trust(machine: Machine, builder: Machine, *, cli: str = 'dotfiles', secret: str = SECRET) -> None:
    """The builder's service holds a signer file for the machine, and the machine holds `secret`.

    A `secret` other than `SECRET` is a box whose every call the service refuses.
    """
    builder.exec(f'printf %s {SECRET} > {SIGNERS}/{machine.environment.machine}', check=True)
    ran(machine, f'{cli} bundle secret set <<< {shlex.quote(secret)}')


def declare_service(machine: Machine, builder: Machine, *, requesting: bool = False) -> None:
    """Write a `config.toml` naming the builder's service, the way a person writes one.

    The deployed symlink is removed first. Written through, it would replace the
    repo's trust copy, which carries the `[network]` table routing falls back to and
    which the declaration check compares with the other trust variant.
    """
    home = machine.environment.home
    machine.exec(f'mkdir -p {home}/.config/dotfiles && rm -f {home}/.config/dotfiles/config.toml', check=True)
    machine.exec(
        f'printf %s {shlex.quote(service_table(builder, requesting=requesting))} > {home}/.config/dotfiles/config.toml', check=True
    )


def ran(machine: Machine, command: str) -> str:
    """Run a command and fail with what it said, not with its exit code alone.

    `Machine.exec(check=True)` raises `CalledProcessError`, whose repr is the argv
    and a number. The transport and every verb here refuse with a sentence naming
    the reason, and that sentence is on stderr — so the one thing worth reading is
    the one thing the failure drops.
    """
    done = machine.exec(command)
    assert done.returncode == 0, f'{command!r} exited {done.returncode}\n{done.stderr or done.stdout}'
    return done.stdout.strip()


def carry(source: Machine, destination: Machine, path: str) -> str:
    """Hand a file from one container to the other, and say where it landed.

    The host is a pipe here and nothing more — `docker cp` twice, through a
    temporary file. That is deliberate for the *first* bundle and only for it: a
    machine installing from a bundle has no dotfiles CLI yet, because the CLI is
    what the bundle installs, so nothing on it could ask a bundle service. Every
    later bundle is asked for with `dotfiles bundle request`.
    """
    name = path.rsplit('/', 1)[-1]
    with tempfile.TemporaryDirectory() as workspace:
        staged = Path(workspace) / name
        docker('cp', f'{source.container}:{path}', str(staged), check=True)
        landed = f'{destination.environment.home}/{name}'
        docker('cp', str(staged), f'{destination.container}:{landed}', check=True)
    destination.exec(f'chown {destination.environment.user} {landed}', user='root', check=True)
    return landed


def stage_full_bundle(builder: Machine, machine: Machine) -> str:
    """Build a full bundle on the networked machine and put it on the offline one.

    Where `dotfiles bundle stage` looks, which is the home directory. No request,
    per `carry` — this is the bundle that arrives before there is anything to run.
    """
    built = build_bundle_in(builder, machine.environment)
    return carry(builder, machine, built)


def build_bundle_in(builder: Machine, target: Environment, *, against: str | None = None) -> str:
    """Build a bundle inside the builder and return the path it printed.

    `--print-path` makes the archive's name the build's return value. The log
    goes to stderr, leaving stdout carrying the path alone, which is what lets
    this be read rather than reconstructed — the name carries a UTC stamp to the
    second and changes every build.

    The arch is passed because the builder is not the target. Its own CPU happens
    to match today and that is a coincidence of both being x86_64 containers, not
    a fact to rely on.
    """
    against_flag = f' --against {shlex.quote(against)}' if against else ''
    profile = f'{builder.environment.home}/target-profiles/{target.machine}.yml'
    document = shlex.quote(yaml.safe_dump(profile_document(target), sort_keys=False))
    builder.exec(f'mkdir -p "$(dirname {profile})" && printf %s {document} > {profile}', check=True)
    built = builder.exec(
        f'cd {builder.environment.home}/dotfiles && '
        f'uv run dotfiles bundle create --profile {shlex.quote(profile)} --arch x86_64{against_flag} --print-path',
        check=True,
    )
    path = built.stdout.strip().splitlines()[-1] if built.stdout.strip() else ''
    assert path, f'the builder printed no path: {built.stderr[-2000:]}'
    return path
