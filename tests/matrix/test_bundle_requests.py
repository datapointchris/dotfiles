"""A box's bundle request and the build that answers it, run against the reference bundle service.

The box half is the real CLI. The service is `reference_bundle_service`, which
verifies every signature against a signers directory and derives each state as the
protocol's table does. Its pod serves a real archive through `bundle_requests.Serving`.
`bundle serve` itself runs through the CLI in the tests that name it.

Every call stays on this host. `allow_loopback` lets HTTP to 127.0.0.1 past the
matrix guard and refuses any other host.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses as dc
import itertools
import json
import os
import re
import stat
import tarfile
import threading
import time
import types
from collections.abc import Callable
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pytest
from reference_bundle_service import ReferenceBundleService
from reference_bundle_service import ThreadPod
from reference_bundle_service import allow_loopback
from reference_bundle_service import free_port
from reference_bundle_service import signers_holding
from referencing import Registry
from referencing import Resource
from typer.testing import CliRunner

from dotfiles import bundle_requests
from dotfiles import bundle_service
from dotfiles import create_bundle
from dotfiles import offline_bundle
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles.commands import staging
from dotfiles.main import app
from dotfiles.providers import bundle
from dotfiles.vocabulary import RESOURCES
from dotfiles.vocabulary import ExitCode
from matrix import harness
from matrix.harness import DECLARES_LAZYGIT
from matrix.harness import LAZYGIT
from matrix.harness import Invocation
from matrix.harness import Sandbox

MACHINE = 'box'
SECRET = 'a-signing-secret-long-enough-for-hmac-sha256-0123456789'
SCHEMAS = Path(__file__).resolve().parents[2] / 'schemas'
PUBLISHED = {path.name: json.loads(path.read_text()) for path in SCHEMAS.glob('*.schema.json')}
REGISTRY: Registry = Registry().with_resources((schema['$id'], Resource.from_contents(schema)) for schema in PUBLISHED.values())
STAMPS = itertools.count(1)


def validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(
        PUBLISHED[f'{name}.schema.json'], registry=REGISTRY, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


def built_bundle(directory: Path, *, rows: dict[str, str] | None = None, filler: int = 0) -> Path:
    """A full bundle for `box`, packed as `bundle create` packs one, with `filler` random bytes inside."""
    name = f'dotfiles-offline-v20261203T19{next(STAMPS):04d}Z-{MACHINE}-linux-x86_64'
    contents = directory / f'{name}-contents' / 'installers'
    harness.bundle_manifest(contents, rows or {'lazygit': '0.45.0'})
    if filler:
        (contents / 'filler.bin').write_bytes(os.urandom(filler))
    archive = directory / f'{name}.tar.gz'
    with tarfile.open(archive, 'w:gz') as packed:
        packed.add(contents, arcname='installers')
    return archive


def declare_service(sandbox: Sandbox, url: str, extra: str = '') -> Path:
    config = sandbox.config / 'dotfiles' / 'config.toml'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f'[bundle_service]\nurl = "{url}"\n{extra}')
    return config


@dc.dataclass
class Exchange:
    """The reference service on this host, what its pod built, and how the next build goes."""

    service: ReferenceBundleService
    url: str
    pod_dir: Path
    built: list[tuple[bundle_requests.Requested, str]] = dc.field(default_factory=list)
    filler: int = 0
    failure: str = ''
    hold_build: threading.Event | None = None

    def build(self, found: bundle_requests.Requested, request_id: str) -> Path:
        self.built.append((found, request_id))
        if self.hold_build is not None:
            self.hold_build.wait()
        if self.failure:
            raise RuntimeError(self.failure)
        return built_bundle(self.pod_dir, filler=self.filler)


@pytest.fixture
def exchange(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch) -> Iterator[Exchange]:
    """A box declaring the reference service, holding the secret its signers directory holds for `box`."""
    allow_loopback(monkeypatch)
    signers = signers_holding(sandbox.root / 'signers', {MACHINE: SECRET})
    found: dict[str, Exchange] = {}

    def launch(request_id: str, document_url: str, token: str) -> ThreadPod:
        return ThreadPod(document_url, token, found['exchange'].build, window=60.0)

    service = ReferenceBundleService(signers, launch, hold_cap=1.0)
    with service.running() as url:
        found['exchange'] = Exchange(service, url, sandbox.root / 'pod')
        declare_service(sandbox, url)
        bundle_service.store_secret(SECRET)
        yield found['exchange']
        if found['exchange'].hold_build is not None:
            found['exchange'].hold_build.set()


def sleeps_recorded(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Every backoff the box's client sleeps, recorded rather than slept."""
    slept: list[float] = []
    real = bundle_service.client_for
    monkeypatch.setattr(bundle_service, 'client_for', lambda machine, service=None: dc.replace(real(machine, service), sleep=slept.append))
    return slept


def lines_of(ran: Invocation) -> str:
    return harness.unwrapped(ran.output)


# ─────────────────────────────────────────────────────────────────────────────
# bundle request
# ─────────────────────────────────────────────────────────────────────────────


def test_a_request_rides_its_states_to_ready_then_downloads_verifies_confirms_and_stages(
    sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    said = lines_of(ran)
    (request_id,) = exchange.service.requests
    assert f'the bundle service accepted request {request_id[:13]} for every bundled entry this status shows behind' in said
    assert 'downloading' in said
    assert 'and told the service' in said
    assert exchange.service.requests[request_id].confirmed

    ((found, built_for),) = exchange.built
    assert built_for == request_id
    assert found.request.machine == MACHINE
    name = next(paths.archive_dir().glob('*.tar.gz')).name
    record = json.loads((paths.archive_dir() / f'{name}{offline_bundle.SIDECAR_SUFFIX}').read_text())
    assert record['name'] == name
    assert (sandbox.staging / name.removesuffix('.tar.gz') / bundle.MANIFEST).is_file()


def test_the_document_a_box_sends_is_one_the_published_request_schema_accepts(
    sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    sandbox.declare(packages=LAZYGIT, profile=DECLARES_LAZYGIT)

    cli('bundle', 'request', '--entry', 'lazygit', catch_exceptions=True)

    (sent,) = exchange.service.documents
    validator('bundle-request').validate(sent)
    assert sent['entries'] == ['lazygit']


def test_a_cut_poll_is_asked_again_with_backoff_and_a_cut_download_resumes_with_range(
    exchange: Exchange, monkeypatch: pytest.MonkeyPatch, cli: Callable[..., Invocation]
) -> None:
    """Three megabytes, so the cut falls past the client's first whole megabyte and the resume asks for the rest."""
    slept = sleeps_recorded(monkeypatch)
    exchange.filler = 3 * 1024 * 1024
    exchange.service.failing_polls = 2
    exchange.service.cut_archive_once = True

    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    assert slept == [2, 4, 2]
    assert exchange.service.archive_ranges == [None, f'bytes={bundle_service.DOWNLOAD_CHUNK_BYTES}-']


def test_a_failed_build_prints_its_error_and_log_tail_then_says_to_ask_again(exchange: Exchange, cli: Callable[..., Invocation]) -> None:
    exchange.failure = 'lazygit publishes no asset for linux/x86_64'

    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.DRIFT
    said = lines_of(ran)
    (request_id,) = exchange.service.requests
    assert f'the builder could not build request {request_id[:13]}: lazygit publishes no asset for linux/x86_64' in said
    assert 'reference pod: the build raised' in said
    assert said.rstrip().endswith(bundle_requests.ASK_AGAIN)


def test_a_refused_signature_names_the_secret_file_and_how_to_set_it(
    sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    (sandbox.root / 'signers' / MACHINE).write_text('another-secret-that-is-also-long-enough-for-hmac-0123')

    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.DRIFT
    said = lines_of(ran)
    assert "the bundle service refused this machine's signature: signature-mismatch" in said
    assert bundle_service.SECRET_FILENAME in said
    assert bundle_service.STORE_SECRET in said
    assert bundle_requests.ASK_AGAIN in said
    assert not exchange.service.requests


def test_a_skewed_clock_is_named_with_its_seconds(exchange: Exchange, cli: Callable[..., Invocation]) -> None:
    exchange.service.clock_offset = 412

    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.DRIFT
    assert re.search(r"refused the signature's time, 41[12] s from its own clock", lines_of(ran)), ran.output


def test_a_box_holding_no_secret_is_told_to_set_one_before_anything_is_sent(exchange: Exchange, cli: Callable[..., Invocation]) -> None:
    bundle_service.secret_path().unlink()

    ran = cli('bundle', 'request', catch_exceptions=True)

    assert ran.exit_code == ExitCode.DRIFT
    assert 'this box holds no signing secret' in lines_of(ran)
    assert not exchange.service.requests


def test_dry_run_prints_the_document_and_sends_nothing(sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]) -> None:
    sandbox.declare(packages=LAZYGIT, profile=DECLARES_LAZYGIT)

    ran = cli('bundle', 'request', '--dry-run', '--entry', 'lazygit', catch_exceptions=True)

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    validator('bundle-request').validate(ran.document)
    assert ran.document['machine'] == MACHINE
    assert ran.document['status']['machine'] == MACHINE
    assert not exchange.service.requests


def test_a_newer_request_from_the_machine_supersedes_the_waiting_one(exchange: Exchange, cli: Callable[..., Invocation]) -> None:
    exchange.service.queued_for = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        asking = pool.submit(cli, 'bundle', 'request', catch_exceptions=True)
        deadline = time.monotonic() + 30
        while not exchange.service.requests:
            assert time.monotonic() < deadline, 'the request never reached the service'
            time.sleep(0.05)
        (first,) = exchange.service.requests
        bundle_service.client_for(MACHINE).submit(exchange.service.requests[first].document)
        ran = asking.result(timeout=30)

    assert ran.exit_code == ExitCode.DRIFT
    assert f'a newer request from this machine took the place of request {first[:13]}' in lines_of(ran)


class Ticking:
    """A monotonic clock that moves a minute each time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 61
        return self.now


def test_the_wait_ends_at_the_queued_limit(exchange: Exchange) -> None:
    exchange.service.queued_for = None
    exchange.service.hold_cap = 0.0
    client = bundle_service.client_for(MACHINE)
    accepted = client.submit(bundle_requests.request_document(None, ()))

    with pytest.raises(bundle_requests.RequestEnded, match=r'no run started for request \S+ within 5 minutes'):
        bundle_requests.waited_for(client, accepted, clock=Ticking())


def test_the_wait_ends_at_the_ready_deadline(exchange: Exchange) -> None:
    exchange.service.hold_cap = 0.0
    exchange.hold_build = threading.Event()
    client = bundle_service.client_for(MACHINE)
    accepted = client.submit(bundle_requests.request_document(None, ()))

    with pytest.raises(bundle_requests.RequestEnded, match=r'request \S+ was not ready within 20 minutes'):
        bundle_requests.waited_for(client, accepted, clock=Ticking())


# ─────────────────────────────────────────────────────────────────────────────
# What an apply does with a request
# ─────────────────────────────────────────────────────────────────────────────

BLOCKED = '\n[network]\nblocked = ["release-assets.githubusercontent.com"]\n'
REQUESTING = f'{bundle_service.REQUEST_FLAG} = true\n'


def test_an_apply_that_may_ask_requests_the_blocked_entry_and_stages_the_answer_in_the_same_run(
    sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    sandbox.declare(packages=LAZYGIT, profile=DECLARES_LAZYGIT)
    declare_service(sandbox, exchange.url, REQUESTING + BLOCKED)

    ran = cli('apply', catch_exceptions=True)

    (sent,) = exchange.service.documents
    assert sent['entries'] == ['lazygit'], ran.output
    (archive,) = paths.archive_dir().glob('*.tar.gz')
    assert (sandbox.staging / archive.name.removesuffix('.tar.gz') / bundle.MANIFEST).is_file(), ran.output


@pytest.mark.parametrize('fault', ['unreached', 'refused', 'no secret', 'failed build'])
def test_an_apply_whose_request_fails_warns_and_ends_as_it_would_have_without_asking(
    fault: str, sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    sandbox.declare(packages=LAZYGIT, profile=DECLARES_LAZYGIT)
    declare_service(sandbox, exchange.url, BLOCKED)
    unasked = cli('apply', catch_exceptions=True)

    url = f'http://127.0.0.1:{free_port()}/api/v1/bundle-requests' if fault == 'unreached' else exchange.url
    declare_service(sandbox, url, REQUESTING + BLOCKED)
    if fault == 'refused':
        (sandbox.root / 'signers' / MACHINE).write_text('another-secret-that-is-also-long-enough-for-hmac-0123')
    if fault == 'no secret':
        bundle_service.secret_path().unlink()
    if fault == 'failed build':
        exchange.failure = 'the build ran out of disk'

    asked = cli('apply', catch_exceptions=True)

    assert asked.exit_code == unasked.exit_code, asked.output
    assert bundle_requests.ASK_AGAIN in lines_of(asked)


def test_a_leftover_remote_table_does_not_stop_an_apply(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    config = sandbox.config / 'dotfiles' / 'config.toml'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[remote]\nroot = "/artifacts"\n\n[remote.transport]\nprogram = "ifiles"\n')
    skipped = chain.from_iterable(('--skip', resource) for resource in RESOURCES if resource != 'symlinks')

    ran = cli('apply', *skipped, catch_exceptions=True)

    assert ran.exit_code == ExitCode.CONVERGED, ran.output


# ─────────────────────────────────────────────────────────────────────────────
# bundle serve
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass
class Served:
    request_id: str
    token_file: Path
    port: int
    calls: list[dict[str, Any]]

    def url(self, route: str) -> str:
        return f'http://127.0.0.1:{self.port}{route}'

    def argv(self, document_url: str, collect_within: str = '30s') -> tuple[str, ...]:
        return (
            'bundle',
            'serve',
            '--request-url',
            document_url,
            '--bearer-token-file',
            str(self.token_file),
            '--listen',
            f'127.0.0.1:{self.port}',
            '--collect-within',
            collect_within,
        )


@pytest.fixture
def served(sandbox: Sandbox, exchange: Exchange, monkeypatch: pytest.MonkeyPatch) -> Served:
    """One request queued at the reference service, whose run is the `bundle serve` a test starts."""
    exchange.service.queued_for = None
    accepted = bundle_service.client_for(MACHINE).submit(bundle_requests.request_document(None, ()))
    token_file = sandbox.root / 'token'
    token_file.write_text(exchange.service.requests[accepted['id']].token + '\n')
    calls: list[dict[str, Any]] = []

    def build(profile: profiles.Profile, arch: str, use_cache: bool, **kwargs: Any) -> Path:
        calls.append({'profile': profile, 'arch': arch, **kwargs})
        return built_bundle(exchange.pod_dir, filler=4096)

    monkeypatch.setattr(create_bundle, 'build', build)
    return Served(accepted['id'], token_file, free_port(), calls)


def record_when_ready(served: Served, deadline: float = 30.0) -> httpx2.Response:
    until = time.monotonic() + deadline
    while True:
        try:
            return httpx2.get(served.url('/record'), timeout=5.0)
        except httpx2.TransportError:
            assert time.monotonic() < until, 'bundle serve never answered /record'
            time.sleep(0.05)


def test_serve_builds_the_request_serves_its_archive_with_range_and_exits_0_on_the_confirm(
    exchange: Exchange, served: Served, cli: Callable[..., Invocation]
) -> None:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        serving = pool.submit(cli, *served.argv(exchange.service.document_url(served.request_id)), catch_exceptions=True)
        record = record_when_ready(served)
        part = httpx2.get(served.url('/archive'), headers={'Range': 'bytes=10-'}, timeout=10.0)
        whole = httpx2.get(served.url('/archive'), timeout=10.0)
        confirmed = httpx2.post(served.url('/received'), timeout=10.0)
        ran = serving.result(timeout=30)

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    assert record.status_code == 200
    validator('bundle-record').validate(record.json())
    assert part.status_code == 206
    assert part.headers['Content-Range'] == f'bytes 10-{len(whole.content) - 1}/{len(whole.content)}'
    assert part.content == whole.content[10:]
    assert whole.headers['Cache-Control'] == 'no-store'
    assert confirmed.status_code == 204

    (call,) = served.calls
    assert call['request'] == served.request_id
    assert call['entries'] == ()
    assert json.loads(Path(call['against']).read_text())['machine'] == MACHINE
    assert not (exchange.pod_dir / record.json()['name']).exists(), 'serve left its archive behind'


def test_serve_exits_1_when_nothing_collects_within_the_window(exchange: Exchange, served: Served, cli: Callable[..., Invocation]) -> None:
    ran = cli(*served.argv(exchange.service.document_url(served.request_id), collect_within='1s'), catch_exceptions=True)

    assert ran.exit_code == ExitCode.DRIFT


def test_serve_answers_a_document_the_schema_refuses_with_409_and_exits_1_once_it_is_read(
    exchange: Exchange, served: Served, cli: Callable[..., Invocation]
) -> None:
    exchange.service.requests[served.request_id].document['arch'] = 'sparc'

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        serving = pool.submit(cli, *served.argv(exchange.service.document_url(served.request_id)), catch_exceptions=True)
        record = record_when_ready(served)
        ran = serving.result(timeout=30)

    assert record.status_code == 409
    assert 'arch' in record.json()['error']
    assert ran.exit_code == ExitCode.DRIFT
    assert not served.calls


def test_serve_names_each_flag_its_run_did_not_pass(cli: Callable[..., Invocation]) -> None:
    ran = cli('bundle', 'serve', catch_exceptions=True)

    assert ran.exit_code == ExitCode.USAGE
    assert '--request-url, --bearer-token-file, --listen required' in harness.unwrapped(ran.stderr)


@pytest.mark.parametrize(
    'broken',
    [
        pytest.param(lambda document: document.pop('status'), id='no status'),
        pytest.param(lambda document: document.update(schema_version=2), id='a later schema version'),
        pytest.param(lambda document: document.update(arch='sparc'), id='an arch no axis has'),
        pytest.param(lambda document: document.update(dotfiles_commit='HEAD'), id='a commit that is not hex'),
        pytest.param(lambda document: document['status'].pop('resources'), id='a status with no resources'),
        pytest.param(lambda document: document['profile'].pop('machine'), id='a profile with no machine'),
    ],
)
def test_the_build_refuses_each_document_the_request_schema_refuses(broken: Callable[[dict[str, Any]], object]) -> None:
    document = bundle_requests.request_document(None, ())
    validator('bundle-request').validate(document)
    bundle_requests.requested(document, MACHINE)

    broken(document)

    with pytest.raises(jsonschema.ValidationError):
        validator('bundle-request').validate(document)
    with pytest.raises(bundle_requests.MalformedRequest):
        bundle_requests.requested(document, MACHINE)


# ─────────────────────────────────────────────────────────────────────────────
# network check, and the secret
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize('expected', ['accepted', 'refused', 'unreached'])
def test_network_check_reads_the_bundle_service_as_accepted_refused_or_unreached(
    expected: str, sandbox: Sandbox, exchange: Exchange, cli: Callable[..., Invocation]
) -> None:
    if expected == 'refused':
        (sandbox.root / 'signers' / MACHINE).write_text('another-secret-that-is-also-long-enough-for-hmac-0123')
    if expected == 'unreached':
        declare_service(sandbox, f'http://127.0.0.1:{free_port()}/api/v1/bundle-requests')

    ran = cli('network', 'check', '--json', catch_exceptions=True)

    assert ran.document['bundle_service']['state'] == expected, ran.output
    if expected != 'accepted':
        assert ran.exit_code == ExitCode.ISSUE


def test_secret_set_writes_what_was_piped_at_0600(sandbox: Sandbox) -> None:
    ran = CliRunner().invoke(app, ['bundle', 'secret', 'set'], input=f'{SECRET}\n')

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    written = bundle_service.secret_path()
    assert written.read_text() == SECRET
    assert stat.S_IMODE(written.stat().st_mode) == 0o600


def test_secret_set_prompts_without_echo_at_a_terminal(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    prompts: list[str] = []

    def getpass(prompt: str) -> str:
        prompts.append(prompt)
        return SECRET

    monkeypatch.setattr(staging.getpass, 'getpass', getpass)
    monkeypatch.setattr(staging, 'sys', types.SimpleNamespace(stdin=types.SimpleNamespace(isatty=lambda: True)))

    ran = CliRunner().invoke(app, ['bundle', 'secret', 'set'])

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    assert prompts == ['bundle service secret: ']
    assert bundle_service.secret_path().read_text() == SECRET
    assert stat.S_IMODE(bundle_service.secret_path().stat().st_mode) == 0o600


def test_secret_set_refuses_a_secret_shorter_than_the_service_accepts(sandbox: Sandbox) -> None:
    ran = CliRunner().invoke(app, ['bundle', 'secret', 'set'], input='short\n')

    assert ran.exit_code == ExitCode.USAGE
    assert not bundle_service.secret_path().exists()
