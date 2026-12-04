"""A bundle service built from the protocol's published schemas, so both dotfiles halves run the whole exchange.

It plays the service's daemon. Each box call is verified with `bundle_service.verified_signer`
against a signers directory laid out as the daemon mounts one. Each request document is
checked against `schemas/bundle-request.schema.json` at the door. A request starts a pod,
state reads are held, the archive is proxied with `Range`, and the box's confirm is
forwarded to the pod. Every state it answers is derived as the design's table derives
it, so a failed build's text is kept from the first 409.

`ProcessPod` is the real `dotfiles bundle serve`, which the docker e2e runs.
`ThreadPod` serves one build through `bundle_requests.Serving` in this process,
because `serve` reconfigures logging and would clobber a box run sharing the process.

As a script it serves until killed:
`python tests/reference_bundle_service.py --listen 0.0.0.0:8443 --signers DIR`.
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import email.utils
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from typing import Protocol
from urllib.parse import urlsplit

import httpx2
import jsonschema
from referencing import Registry
from referencing import Resource

from dotfiles import bundle_requests
from dotfiles import bundle_service
from dotfiles import offline_bundle
from dotfiles.bundle_service import ENDED
from dotfiles.bundle_service import WAITED_OUT
from dotfiles.bundle_service import RequestState as State

SCHEMAS = Path(__file__).resolve().parents[1] / 'schemas'
PUBLISHED = {path.name: json.loads(path.read_text()) for path in SCHEMAS.glob('*.schema.json')}
REGISTRY: Registry = Registry().with_resources((schema['$id'], Resource.from_contents(schema)) for schema in PUBLISHED.values())


def validator(name: str) -> jsonschema.Draft202012Validator:
    """A validator for one published schema, with every other schema resolvable by its `$id`."""
    return jsonschema.Draft202012Validator(
        PUBLISHED[f'{name}.schema.json'], registry=REGISTRY, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


BASE = '/api/v1/bundle-requests'
HOLD_CAP_SECONDS = 25.0
HOLD_STEP_SECONDS = 0.05
WAIT = re.compile(r'(?:^|[\s,;])wait=(\d+)')
REQUEST_PATH = re.compile(r'^(?P<id>[0-9a-f-]{36})(?:/(?P<leaf>archive|received|document))?$')

ORIGINAL_HANDLE_REQUEST = httpx2.HTTPTransport.handle_request
ORIGINAL_GET = httpx2.get
LOOPBACK = frozenset({'127.0.0.1', 'localhost', '::1'})


class LeftTheLoopback(BaseException):
    """A test talking to the reference service reached a host other than this one.

    Not an `Exception`, for the reason the suite's `ReachedTheNetwork` is not one:
    code under test catching `Exception` would read it as an unreachable host.
    """


def allow_loopback(monkeypatch: Any) -> None:
    """Let HTTP through to this host alone, past the suite's guard that refuses every request."""

    def handle(transport: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        if request.url.host not in LOOPBACK:
            raise LeftTheLoopback(f'a reference service test reached {request.url.host}')
        return ORIGINAL_HANDLE_REQUEST(transport, request)

    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', handle)
    monkeypatch.setattr(httpx2, 'get', ORIGINAL_GET)


def uuid7() -> str:
    """A UUIDv7, as the daemon mints one: 48 bits of Unix milliseconds, then random bits."""
    milliseconds = int(time.time() * 1000) & ((1 << 48) - 1)
    random = int.from_bytes(os.urandom(10), 'big')
    value = (milliseconds << 80) | (0x7 << 76) | (((random >> 62) & 0xFFF) << 64) | (0b10 << 62) | (random & ((1 << 62) - 1))
    return str(uuid.UUID(int=value))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return int(probe.getsockname()[1])


# ─────────────────────────────────────────────────────────────────────────────
# Pods
# ─────────────────────────────────────────────────────────────────────────────


class Pod(Protocol):
    url: str

    def exit_code(self) -> int | None: ...

    def stop(self) -> None: ...


PodLauncher = Callable[[str, str, str], Pod]
"""Start a pod for one request: its id, the URL its document is read from, and its bearer token."""


class ProcessPod:
    """The real `dotfiles bundle serve`, as the run's pod starts it."""

    def __init__(
        self, command: tuple[str, ...], request_id: str, document_url: str, token: str, workdir: Path, collect_within: str
    ) -> None:
        workdir.mkdir(parents=True, exist_ok=True)
        token_file = workdir / f'{request_id}.token'
        token_file.write_text(token)
        token_file.chmod(0o600)
        port = free_port()
        self.url = f'http://127.0.0.1:{port}'
        self.log = workdir / f'{request_id}.log'
        with self.log.open('wb') as log:
            self.process = subprocess.Popen(
                [
                    *command,
                    'bundle',
                    'serve',
                    '--request-url',
                    document_url,
                    '--bearer-token-file',
                    str(token_file),
                    '--listen',
                    f'127.0.0.1:{port}',
                    '--collect-within',
                    collect_within,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    def exit_code(self) -> int | None:
        return self.process.poll()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()


Build = Callable[[bundle_requests.Requested, str], Path]
"""What a `ThreadPod` builds: the checked request and its id in, an archive out."""


class ThreadPod:
    """One build served through `bundle_requests.Serving` on a thread, its request read and checked as `serve` checks it."""

    def __init__(self, document_url: str, token: str, build: Build, window: float) -> None:
        self.port = free_port()
        self.url = f'http://127.0.0.1:{self.port}'
        self.serving: bundle_requests.Serving | None = None
        self.code: int | None = None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, args=(document_url, token, build, window), daemon=True)
        self.thread.start()

    def run(self, document_url: str, token: str, build: Build, window: float) -> None:
        try:
            answer = bundle_service.request_document(document_url, token)
            found = bundle_requests.requested(answer.get('document'), str(answer.get('machine', '')))
            archive = build(found, str(answer['id']))
            outcome: bundle_requests.Built | bundle_requests.Failed = bundle_requests.Built(
                archive, offline_bundle.described_record(archive)
            )
        except Exception as failed:
            outcome = bundle_requests.Failed(str(failed) or type(failed).__name__, ('reference pod: the build raised',))
        if self.stopped.is_set():
            self.code = 143
            return
        self.serving = bundle_requests.Serving(outcome)
        collected = self.serving.until_collected(('127.0.0.1', self.port), window)
        self.code = 143 if self.stopped.is_set() else 0 if collected else 1

    def exit_code(self) -> int | None:
        return self.code

    def stop(self) -> None:
        self.stopped.set()
        if self.serving is not None:
            self.serving.done.set()


# ─────────────────────────────────────────────────────────────────────────────
# The service
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass
class Tracked:
    id: str
    machine: str
    document: dict[str, Any]
    token: str
    pod: Pod | None = None
    superseded_by: str = ''
    confirmed: bool = False
    failure: dict[str, Any] | None = None
    """The first 409's `{error, log_tail}`, kept so a later read loses nothing."""


class ReferenceBundleService:
    """The bundle service's routes, in Python, with the faults a test asks for.

    `queued_for` is how long a request waits for its pod, and None keeps it queued.
    `failing_polls` answers that many state reads with 503, and `failing_receipts`
    answers that many receipts with 503. `cut_archive_once` ends
    the first archive transfer halfway. `clock_offset` runs this service's clock ahead.
    """

    def __init__(
        self,
        signers: Path,
        launch: PodLauncher,
        *,
        base: str = BASE,
        hold_cap: float = HOLD_CAP_SECONDS,
        queued_for: float | None = 0.0,
        clock_offset: float = 0.0,
    ) -> None:
        self.signers = bundle_service.SignerDirectory(signers)
        self.launch = launch
        self.base = base.rstrip('/')
        self.hold_cap = hold_cap
        self.queued_for = queued_for
        self.clock_offset = clock_offset
        self.failing_polls = 0
        self.failing_receipts = 0
        self.cut_archive_once = False
        self.requests: dict[str, Tracked] = {}
        self.documents: list[dict[str, Any]] = []
        """Every request document accepted, in order, for a test checking it against the schema."""
        self.archive_ranges: list[str | None] = []
        """The `Range` of each archive read, in order."""
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.listen_url = ''

    def now(self) -> float:
        return time.time() + self.clock_offset

    @contextmanager
    def running(self, listen: tuple[str, int] = ('127.0.0.1', 0)) -> Iterator[str]:
        """Serve on a thread, answering with the base URL a box's `[bundle_service]` names."""
        self.server = ThreadingHTTPServer(listen, handler_for(self))
        self.server.daemon_threads = True
        host = listen[0] if listen[0] not in ('', '0.0.0.0') else '127.0.0.1'
        self.listen_url = f'http://{host}:{self.server.server_port}'
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'{self.listen_url}{self.base}'
        finally:
            for tracked in self.requests.values():
                if tracked.pod is not None:
                    tracked.pod.stop()
            self.server.shutdown()
            self.server.server_close()

    def document_url(self, request_id: str) -> str:
        return f'{self.listen_url}{self.base}/{request_id}/document'

    # The box's calls ─────────────────────────────────────────────────────────

    def submit(self, signer: str, body: bytes) -> tuple[int, Any]:
        try:
            document = json.loads(body)
        except ValueError:
            return 400, {'error': 'malformed-request', 'detail': 'the body is not JSON'}
        if not isinstance(document, dict):
            return 400, {'error': 'malformed-request', 'detail': 'the body is not a JSON object'}
        bundle_service.require_own_document(document, signer)
        refused = jsonschema.exceptions.best_match(validator('bundle-request').iter_errors(document))
        if refused is not None:
            return 400, {'error': 'malformed-request', 'detail': refused.message}
        tracked = Tracked(uuid7(), signer, document, secrets.token_urlsafe(24))
        with self.lock:
            for earlier in self.requests.values():
                if earlier.machine == signer and self.state_of(earlier, probe=False)['state'] not in ENDED:
                    earlier.superseded_by = tracked.id
                    if earlier.pod is not None:
                        earlier.pod.stop()
            self.requests[tracked.id] = tracked
            self.documents.append(document)
        if self.queued_for == 0:
            self.start_pod(tracked)
        elif self.queued_for is not None:
            threading.Timer(self.queued_for, self.start_pod, args=(tracked,)).start()
        return 202, {'id': tracked.id, 'machine': signer, 'state': State.QUEUED}

    def start_pod(self, tracked: Tracked) -> None:
        if tracked.superseded_by:
            return
        tracked.pod = self.launch(tracked.id, self.document_url(tracked.id), tracked.token)

    def live(self, signer: str) -> list[dict[str, Any]]:
        states = [self.state_of(tracked) for tracked in list(self.requests.values()) if tracked.machine == signer]
        return [state for state in states if state['state'] not in ENDED]

    def held(self, tracked: Tracked, wait: float) -> dict[str, Any]:
        """The request's state, held while it reads queued or building and has not moved."""
        first = self.state_of(tracked)
        deadline = time.monotonic() + min(wait, self.hold_cap)
        while first['state'] in WAITED_OUT and time.monotonic() < deadline:
            time.sleep(HOLD_STEP_SECONDS)
            moved = self.state_of(tracked)
            if moved['state'] != first['state']:
                return moved
        return self.state_of(tracked)

    def state_of(self, tracked: Tracked, *, probe: bool = True) -> dict[str, Any]:
        """The request state the design's table derives from the run and the pod's `/record`."""
        answer: dict[str, Any] = {'id': tracked.id, 'machine': tracked.machine}
        if tracked.superseded_by:
            return answer | {'state': State.SUPERSEDED}
        if tracked.confirmed:
            return answer | {'state': State.COLLECTED}
        if tracked.failure is not None:
            return answer | {'state': State.FAILED} | tracked.failure
        pod = tracked.pod
        if pod is None:
            return answer | {'state': State.QUEUED}
        code = pod.exit_code()
        if code == 0:
            return answer | {'state': State.FAILED, 'error': 'the run ended before the box confirmed', 'log_tail': []}
        if code is not None:
            return answer | {'state': State.FAILED, 'error': f'the run exited {code}', 'log_tail': []}
        if not probe:
            return answer | {'state': State.BUILDING}
        try:
            record = httpx2.get(f'{pod.url}/record', timeout=5.0)
        except httpx2.TransportError:
            return answer | {'state': State.BUILDING}
        if record.status_code == 200:
            return answer | {'state': State.READY, 'record': record.json(), 'archive': f'{self.base}/{tracked.id}/archive'}
        if record.status_code == 409:
            said = record.json()
            tracked.failure = {'error': str(said.get('error', '')), 'log_tail': list(said.get('log_tail', []))}
            return answer | {'state': State.FAILED} | tracked.failure
        return answer | {'state': State.BUILDING}

    def forward_receipt(self, tracked: Tracked) -> tuple[int, Any]:
        if tracked.pod is None:
            return 409, {'error': 'not-ready', 'detail': 'no pod is serving this request'}
        try:
            forwarded = httpx2.post(f'{tracked.pod.url}/received', timeout=10.0)
        except httpx2.TransportError as unreached:
            return 502, {'error': 'pod-unreached', 'detail': str(unreached)}
        if forwarded.status_code in (200, 204):
            tracked.confirmed = True
            return 204, None
        return forwarded.status_code, forwarded.json()


def handler_for(service: ReferenceBundleService) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self) -> None:
            self.route('GET')

        def do_POST(self) -> None:
            self.route('POST')

        def route(self, method: str) -> None:
            path = urlsplit(self.path).path
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            if path != service.base and not path.startswith(f'{service.base}/'):
                self.answer(404, {'error': 'not-found', 'detail': path})
                return
            leaf = path[len(service.base) :].lstrip('/')
            found = REQUEST_PATH.fullmatch(leaf) if leaf else None
            if leaf and found is None:
                self.answer(404, {'error': 'not-found', 'detail': path})
                return
            if found is not None and found['leaf'] == 'document' and method == 'GET':
                self.answer_document(found['id'])
                return
            try:
                signer = bundle_service.verified_signer(
                    bundle_service.Call(method, path, body), dict(self.headers.items()), service.signers, now=int(service.now())
                )
                self.answer_box(method, signer, found, body)
            except bundle_service.CallRefused as refused:
                self.answer(refused.reason.status, {'error': str(refused.reason), 'detail': refused.detail})

        def answer_box(self, method: str, signer: str, found: re.Match[str] | None, body: bytes) -> None:
            if found is None:
                if method == 'POST':
                    self.answer(*service.submit(signer, body))
                else:
                    self.answer(200, service.live(signer))
                return
            tracked = service.requests.get(found['id'])
            if tracked is None or tracked.machine != signer:
                self.answer(404, {'error': 'not-found', 'detail': f'no request {found["id"]} from {signer}'})
                return
            leaf = found['leaf']
            if leaf is None and method == 'GET':
                if service.failing_polls:
                    service.failing_polls -= 1
                    self.answer(503, {'error': 'unavailable', 'detail': 'the reference service was told to fail this read'})
                    return
                wait = WAIT.search(self.headers.get('Prefer', ''))
                self.answer(200, service.held(tracked, float(wait[1]) if wait else 0.0))
            elif leaf == 'archive' and method == 'GET':
                self.proxy_archive(tracked)
            elif leaf == 'received' and method == 'POST' and service.failing_receipts:
                service.failing_receipts -= 1
                self.answer(503, {'error': 'unavailable', 'detail': 'the reference service was told to fail this receipt'})
            elif leaf == 'received' and method == 'POST':
                self.answer(*service.forward_receipt(tracked))
            else:
                self.answer(405, {'error': 'method-not-allowed', 'detail': f'{method} {self.path}'})

        def answer_document(self, request_id: str) -> None:
            tracked = service.requests.get(request_id)
            offered = self.headers.get('Authorization', '').removeprefix('Bearer ').strip()
            if tracked is None or not secrets.compare_digest(offered, tracked.token):
                self.answer(403, {'error': 'forbidden', 'detail': 'this token reads no such request'})
                return
            self.answer(200, {'id': tracked.id, 'machine': tracked.machine, 'document': tracked.document})

        def proxy_archive(self, tracked: Tracked) -> None:
            if tracked.pod is None:
                self.answer(409, {'error': 'not-ready', 'detail': 'no pod is serving this request'})
                return
            wanted = self.headers.get('Range')
            service.archive_ranges.append(wanted)
            cut, service.cut_archive_once = service.cut_archive_once, False
            try:
                with httpx2.stream('GET', f'{tracked.pod.url}/archive', headers={'Range': wanted} if wanted else {}, timeout=60.0) as pod:
                    self.send_response(pod.status_code)
                    for name in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges'):
                        if name in pod.headers:
                            self.send_header(name, pod.headers[name])
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    stop_at = int(pod.headers.get('Content-Length', '0')) // 2 if cut else None
                    sent = 0
                    for chunk in pod.iter_raw():
                        if stop_at is not None and sent + len(chunk) >= stop_at:
                            self.wfile.write(chunk[: stop_at - sent])
                            self.wfile.flush()
                            self.close_connection = True
                            self.connection.shutdown(socket.SHUT_RDWR)
                            return
                        self.wfile.write(chunk)
                        sent += len(chunk)
            except httpx2.TransportError as unreached:
                self.answer(502, {'error': 'pod-unreached', 'detail': str(unreached)})

        def answer(self, status: int, body: Any) -> None:
            encoded = b'' if body is None else json.dumps(body).encode()
            self.send_response(status)
            if body is not None:
                self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def date_time_string(self, timestamp: float | None = None) -> str:
            return email.utils.formatdate(service.now() if timestamp is None else timestamp, usegmt=True)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def signers_holding(directory: Path, secrets_by_machine: Mapping[str, str]) -> Path:
    """A signers directory, one file per machine, as the daemon's mounted Secret lays them out."""
    directory.mkdir(parents=True, exist_ok=True)
    for machine, secret in secrets_by_machine.items():
        (directory / machine).write_text(secret)
    return directory


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--listen', default='127.0.0.1:8443', help='host:port to serve the routes on')
    parser.add_argument('--signers', type=Path, required=True, help='the directory holding one secret file per machine')
    parser.add_argument('--base', default=BASE)
    parser.add_argument('--pod-command', default='', help='the dotfiles command a pod runs, split on spaces')
    parser.add_argument('--collect-within', default='10m')
    parser.add_argument('--workdir', type=Path, default=Path(tempfile.gettempdir()) / 'reference-bundle-service')
    parsed = parser.parse_args(argv)
    command = tuple(parsed.pod_command.split()) or (str(Path(sys.executable).with_name('dotfiles')),)

    def launch(request_id: str, document_url: str, token: str) -> Pod:
        return ProcessPod(command, request_id, document_url, token, parsed.workdir, parsed.collect_within)

    service = ReferenceBundleService(parsed.signers, launch, base=parsed.base)
    with service.running(bundle_requests.listen_address(parsed.listen)) as url:
        print(f'serving {url}', flush=True)
        threading.Event().wait()


if __name__ == '__main__':
    main()
