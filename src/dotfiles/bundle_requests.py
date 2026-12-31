"""A restricted box's request for a bundle, and the build that answers one request.

The box composes the request document, sends it to the bundle service it
declares, and rides the request's states to `ready`. It downloads the archive,
verifies it against its record, tells the service it arrived, and stages it.

The build runs where a network is. Its run hands it one URL, and it reads the
request document from there. It builds the bundle, serves the record and the
archive until the box confirms, then exits. Nothing is stored between requests.
`docs/architecture/offline-bundles.md` holds the protocol, and `bundle_service`
makes every call.
"""

from __future__ import annotations

import collections
import dataclasses as dc
import datetime as dt
import json
import logging as stdlib_logging
import re
import threading
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Literal

from dotfiles import bundle_service
from dotfiles import coordinates as axes
from dotfiles import create_bundle
from dotfiles import installed_engine
from dotfiles import logging
from dotfiles import offline_bundle
from dotfiles import output
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import publishing
from dotfiles import runs
from dotfiles import sinks
from dotfiles import status as status_document
from dotfiles.bundle_service import RequestState as State
from dotfiles.refusal import Refusal
from dotfiles.resources import OutcomeStatus
from dotfiles.results import Lens
from dotfiles.session import Session
from dotfiles.vocabulary import ExitCode

log = logging.get_logger('bundle-requests')

SCHEMA_VERSION = 1
QUEUED_LIMIT_SECONDS = 5 * 60
"""How long a request may sit queued before the box stops waiting. No run started means a full cluster or a stopped service."""

READY_DEADLINE_SECONDS = 20 * 60
"""How long the box waits for `ready` in all. It sits above the longest full build, with a margin for a slow mirror."""

STILL_BUILDING_EVERY_SECONDS = 60
LOG_TAIL_LINES = 40
ASK_AGAIN = 'ask again: dotfiles bundle request'

BUILD_VERB = 'build'
"""Each build files its run record under this verb, so `dotfiles report list` shows each build.

Outside `vocabulary.RECONCILE_VERBS`, so `report latest` never answers with one."""


class MalformedRequest(Refusal):
    """A request document that is not what the bundle request schema says one is."""


class RequestEnded(Refusal):
    """A request that ended without a bundle: failed, superseded, or out of time.

    `tail` is the build log's last lines, printed under the ending line.
    """

    def __init__(self, message: str, *, tail: Sequence[str] = (), advice: str = '') -> None:
        super().__init__(message, advice=advice)
        self.tail = tuple(tail)


def short(request_id: str) -> str:
    """The id as a person reads it: its time half, which tells one request from the next."""
    return request_id[:13]


def now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')


COMMIT = re.compile(r'^[0-9a-f]{0,40}$')


def dotfiles_commit() -> str:
    """Which commit this box's engine was built from, cut to twelve characters, else empty.

    The stamp answers for a build from a clone, and a version between tags names
    its commit after the `+`. A release from the index names neither, and its
    version is its tag.
    """
    found = (installed_engine.commit() or installed_engine.version().partition('+')[2])[:12]
    return found if COMMIT.fullmatch(found) else ''


# ─────────────────────────────────────────────────────────────────────────────
# The request document
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True)
class Composed:
    """A request document, and what the publishing gate withheld from its status or refused in it."""

    document: dict[str, Any]
    screen: publishing.Screened


def composed(profile: Path | None, entries: Sequence[str]) -> Composed:
    """This box's request document, its status screened by the publishing gate. Nothing is sent."""
    session = Session.resolve(profile)
    found = status_document.composed(profile)
    screen = publishing.screened(found.document, publishing.identifying(found.hostname))
    document = {
        'schema_version': SCHEMA_VERSION,
        'machine': session.machine_name,
        'arch': str(axes.detect_arch()),
        'status': screen.document,
        'requested_at': now(),
        'dotfiles_commit': dotfiles_commit(),
        'dotfiles_version': installed_engine.version(),
        'entries': list(entries),
        'profile': dc.replace(session.profile, overlays=()).as_dict(),
    }
    return Composed(document, screen)


def request_document(profile: Path | None, entries: Sequence[str]) -> dict[str, Any]:
    """The request document to send, or the gate's refusal naming every row it would not let leave."""
    found = composed(profile, entries)
    publishing.publishable(found.document['status'], publishing.configured_hostname())
    return found.document


CommitText = Annotated[str, profiles.Matches(r'^[0-9a-f]{0,40}$', 'a git commit in lower-case hex')]
EntryName = Annotated[str, profiles.Matches(r'.', 'an entry name')]


@dc.dataclass(frozen=True, slots=True)
class Request:
    """A request document's fields that are not documents of their own, read as input from another machine."""

    schema_version: Literal[1]
    machine: profiles.MachineName
    arch: axes.Arch
    requested_at: str
    dotfiles_commit: CommitText
    entries: tuple[EntryName, ...]
    dotfiles_version: str = ''


@dc.dataclass(frozen=True, slots=True)
class Requested:
    """A checked request: its fields, the profile it resolves, and the status measured on the box."""

    request: Request
    profile: profiles.Profile
    status: Mapping[str, Any]


STATUS_REQUIRED = ('version', 'verb', 'machine', 'checked', 'scope', 'verdict', 'resources')
RESOURCE_REQUIRED = ('address', 'verdict', 'findings', 'others', 'examined')


def requested(document: Any, signer: str) -> Requested:
    """The whole request document checked as `schemas/bundle-request.schema.json` reads it, or every reason it fails.

    `profile.from_mapping` reads the profile, as it reads every profile file. `machine`, `status.machine` and `profile.machine` all name the
    machine that signed the request.
    """
    if not isinstance(document, Mapping):
        raise MalformedRequest(f'the request document is {profiles.described(document)}, where a mapping is expected')
    fields = {key: value for key, value in document.items() if key not in ('status', 'profile')}
    problems = [f'the request document carries no {key}' for key in ('status', 'profile') if key not in document]
    try:
        request: Request | None = profiles.build(Request, fields, 'request')
    except profiles.Misread as misread:
        request = None
        problems.extend(misread.problems)
    if request is not None:
        try:
            dt.datetime.fromisoformat(request.requested_at)
        except ValueError:
            problems.append(f'request.requested_at is {request.requested_at!r}, which is not a date and time')
        if request.machine != signer:
            problems.append(f'{signer} signed a request document for {request.machine}')

    status = document.get('status')
    problems.extend(status_problems(status, signer))
    try:
        declared = profiles.from_mapping(document.get('profile'), 'the profile in the request')
    except profiles.ProfileError as refused:
        problems.append(str(refused))
        declared = None
    if declared is not None and declared.machine != signer:
        problems.append(f'the profile in the request names {declared.machine}, and {signer} signed it')
    if problems or request is None or declared is None or not isinstance(status, Mapping):
        raise MalformedRequest(
            'the request document is not one the bundle request schema accepts:\n' + '\n'.join(problems) + '\n' + versions(document)
        )
    return Requested(request, declared, status)


def versions(document: Mapping[str, Any]) -> str:
    """The line a refused request ends with: the requesting box's dotfiles and this build's, each as that side reports it.

    It draws nothing from the two. Which side a person would call behind depends
    on what the build cannot see, such as a box held to an older release on
    purpose. A version that cannot be read is `unread`.
    """
    sent = document.get('dotfiles_version') or document.get('dotfiles_commit')
    box = sent if isinstance(sent, str) and sent else 'unread'
    return f'versions: requesting box dotfiles {box}, build dotfiles {installed_engine.version() or "unread"}'


def status_problems(status: Any, machine: str) -> list[str]:
    """Why `status` is not the status document the request schema names, empty where it is."""
    if not isinstance(status, Mapping):
        return [f'request.status is {profiles.described(status)}, where a mapping is expected']
    problems = [f'request.status.{key} is required and missing' for key in STATUS_REQUIRED if key not in status]
    if 'version' in status and status['version'] != status_document.VERSION:
        problems.append(f'request.status.version is {status["version"]!r}. This dotfiles reads {status_document.VERSION}')
    if 'verb' in status and status['verb'] not in [str(lens) for lens in Lens]:
        problems.append(f'request.status.verb is {status["verb"]!r}, which is no lens')
    if 'machine' in status and status['machine'] != machine:
        problems.append(f'request.status.machine is {status["machine"]!r}, and {machine} signed the request')
    if 'checked' in status:
        try:
            dt.datetime.fromisoformat(str(status['checked']))
        except ValueError:
            problems.append(f'request.status.checked is {status["checked"]!r}, which is not a date and time')
    written_by = status.get(publishing.WRITTEN_BY, '')
    if not isinstance(written_by, str) or not publishing.DISCRIMINATOR.fullmatch(written_by):
        problems.append(f'request.status.written_by is {written_by!r}, which is not one part of a filename')
    resources = status.get('resources', [])
    if not isinstance(resources, list) or not all(isinstance(row, Mapping) for row in resources):
        return [*problems, 'request.status.resources is not a list of mappings']
    for index, row in enumerate(resources):
        problems.extend(f'request.status.resources[{index}].{key} is required and missing' for key in RESOURCE_REQUIRED if key not in row)
    return problems


def status_file(status: Mapping[str, Any]) -> Path:
    """Write a request's status into the status cache, under the name its own box gives a status."""
    checked = dt.datetime.fromisoformat(str(status['checked']))
    name = publishing.status_filename(str(status['machine']), checked, str(status.get(publishing.WRITTEN_BY, '')) or 'unnamed')
    written = paths.status_cache() / name
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text(json.dumps(status, indent=2) + '\n')
    return written


# ─────────────────────────────────────────────────────────────────────────────
# The restricted box
# ─────────────────────────────────────────────────────────────────────────────


def said(message: str, *, warning: bool = False) -> None:
    """One step on the box's side, as a line of the run's output and of its log file.

    Debug in the file, so the console sink does not print it a second time beside
    the rendered line.
    """
    if warning:
        log.debug(message, warning=True)
        output.warn(message)
        return
    log.debug(message)
    output.render_note(message)


def pointed(advice: str) -> None:
    """What to do next, as the run's advice line and a line of its log file."""
    log.debug(advice)
    output.hint(advice)


ASKED_AGAIN = (bundle_service.CallEnded, RequestEnded, offline_bundle.StagingError)
"""The endings that a later request can get past, so each is followed by the line saying to ask again."""


def ended(refused: Refusal) -> None:
    """Print an ending: its line, the build log's tail where it carries one, its fix, then the line saying to ask again."""
    said(str(refused), warning=True)
    for line in getattr(refused, 'tail', ()):
        said(f'  {line}')
    if refused.advice:
        pointed(refused.advice)
    if isinstance(refused, ASKED_AGAIN):
        pointed(ASK_AGAIN)


def obtain_bundle(profile: Path | None, entries: Sequence[str]) -> Path | None:
    """Ask the bundle service for a bundle carrying `entries`, wait for it, then download, verify and stage it.

    Returns the archive it staged, or None once the output has said why there is
    none. An apply goes on and installs the rest either way.
    """
    try:
        return requested_and_staged(profile, tuple(sorted(set(entries))))
    except Refusal as refused:
        ended(refused)
        return None


def refuse_unbundled(profile: Path | None, entries: Sequence[str]) -> None:
    """Refuse an entry this machine's plan bundles nothing under, before anything is sent.

    The build refuses the same names the same way, after a request and a wait.
    `create_bundle.left_out_of` is the one judge for both ends.
    """
    try:
        create_bundle.left_out_of(Session.resolve(profile).plan, tuple(entries))
    except create_bundle.BundleError as refused:
        raise Refusal(str(refused), code=ExitCode.USAGE) from refused


def requester(*, offline: bool, forced: bool) -> Callable[[Path | None, Sequence[str]], Path | None] | None:
    """`obtain_bundle` where an apply may ask the bundle service for what it is missing, or None.

    `--request-bundle` always may, `--offline` included. Otherwise the box's
    `[bundle_service]` decides, and `--offline` never reaches the service on its own.
    """
    if forced:
        return obtain_bundle
    if offline:
        return None
    found = bundle_service.read()
    if found.problem:
        output.warn(f'the {bundle_service.TABLE} table cannot be read, so this run asks for no bundle: {found.problem}')
        return None
    if found.service is None or not found.service.request_bundle_when_blocked_items_are_behind:
        return None
    return obtain_bundle


def requested_and_staged(profile: Path | None, entries: tuple[str, ...]) -> Path:
    service = bundle_service.require()
    session = Session.resolve(profile)
    client = bundle_service.client_for(session.machine_name, service)
    document = request_document(profile, entries)

    accepted = client.submit(document)
    request_id = str(accepted['id'])
    wanted = ', '.join(entries) if entries else 'every bundled entry this status shows behind'
    said(f'the bundle service accepted request {short(request_id)} for {wanted}')

    ready = waited_for(client, accepted)
    record = record_in(ready, session.machine_name)
    said(f'ready: {record.name}, {megabytes(record.size)}')
    current = sorted(name for key in record.description.current if (name := key.split('/', 1)[-1]) in entries)
    if current:
        said(f'{", ".join(current)} already current on this box, so the bundle leaves them out')
    for name, reason in sorted(record.description.unstaged.items()):
        said(f'the builder could not stage {name}, so it stays as it is: {reason}', warning=True)

    said(f'downloading {megabytes(record.size)}')
    archive = client.download(str(ready['archive']), paths.archive_dir() / record.name, record.size, record.sha256)
    (paths.archive_dir() / f'{record.name}{offline_bundle.SIDECAR_SUFFIX}').write_text(json.dumps(record.as_dict(), indent=2) + '\n')
    said(f'verified it against its record, sha256 {record.sha256[:12]}')
    try:
        client.acknowledge(request_id)
    except bundle_service.CallEnded as unheard:
        said(f'the service did not hear that it arrived, so its build stops at its collect window: {unheard}', warning=True)

    box = publishing.discriminator(publishing.configured_hostname())
    staged = offline_bundle.stage(archive, session.machine_name, box)
    said(f'staged at {paths.under_home(staged)}')
    return archive


def megabytes(size: int) -> str:
    return f'{size / (1024 * 1024):.1f} MB'


def local_time() -> str:
    return dt.datetime.now().astimezone().strftime('%H:%M:%S %Z')


def waited_for(client: bundle_service.Client, answer: Mapping[str, Any], clock: Callable[[], float] = time.monotonic) -> Mapping[str, Any]:
    """Ride the request's states to `ready`, ending at the queued limit, the ready deadline, a failure or a newer request."""
    request_id = str(answer['id'])
    began = clock()
    last_said = began
    seen: set[str] = set()
    while True:
        state = answer.get('state')
        if state not in seen:
            seen.add(str(state))
            if state == State.QUEUED:
                said('queued, waiting for a run')
            elif state == State.BUILDING:
                said(f'building on a run, first seen at {local_time()}')
                last_said = clock()
        if state == State.READY:
            return answer
        if state == State.FAILED:
            tail = answer.get('log_tail')
            raise RequestEnded(
                f'the builder could not build request {short(request_id)}: {answer.get("error", "no reason given")}',
                tail=[str(line) for line in tail] if isinstance(tail, list) else (),
            )
        if state == State.SUPERSEDED:
            raise RequestEnded(f'a newer request from this machine took the place of request {short(request_id)}')
        if state == State.COLLECTED:
            raise RequestEnded(f'request {short(request_id)} reads collected, and this box never downloaded it')
        if state not in bundle_service.WAITED_OUT:
            raise bundle_service.UnexpectedAnswer(f'the bundle service answered request {short(request_id)} with the state {state!r}')

        waited = clock() - began
        if state == State.QUEUED and waited > QUEUED_LIMIT_SECONDS:
            raise RequestEnded(f'no run started for request {short(request_id)} within {QUEUED_LIMIT_SECONDS // 60} minutes')
        if waited > READY_DEADLINE_SECONDS:
            raise RequestEnded(f'request {short(request_id)} was not ready within {READY_DEADLINE_SECONDS // 60} minutes')
        if state == State.BUILDING and clock() - last_said >= STILL_BUILDING_EVERY_SECONDS:
            said(f'still building, {int(waited) // 60}m{int(waited) % 60:02d}s in')
            last_said = clock()
        answer = client.state(request_id)


RECORD_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$')
SHA256 = re.compile(r'^[0-9a-f]{64}$')


def record_in(answer: Mapping[str, Any], machine: str) -> offline_bundle.Record:
    """A ready state's record, refused where it names a path, carries no size or digest, or was built for another machine.

    The name is checked before anything is written under it, because it becomes a
    filename in the archive cache.
    """
    record = offline_bundle.record_from(answer.get('record'))
    archive = answer.get('archive')
    problems = []
    if not RECORD_NAME.fullmatch(record.name):
        problems.append(f'its archive name {record.name!r} is not one filename')
    if record.size < 1:
        problems.append('it names no size')
    if not SHA256.fullmatch(record.sha256):
        problems.append('it names no sha256')
    if not isinstance(archive, str) or not archive.startswith('/'):
        problems.append('it names no archive path')
    if record.description.machine != machine:
        problems.append(f'it was built for {record.description.machine or "no machine"}, and this machine is {machine}')
    if problems:
        raise bundle_service.UnexpectedAnswer(f'the ready state the bundle service answered cannot be used: {"; ".join(problems)}')
    return record


# ─────────────────────────────────────────────────────────────────────────────
# The build
# ─────────────────────────────────────────────────────────────────────────────


class LogTail(stdlib_logging.Handler):
    """The last lines a build logged, for the failure the box prints."""

    def __init__(self) -> None:
        super().__init__(level=stdlib_logging.INFO)
        self.lines: collections.deque[str] = collections.deque(maxlen=LOG_TAIL_LINES)

    def emit(self, record: stdlib_logging.LogRecord) -> None:
        message = record.msg.get('event', '') if isinstance(record.msg, dict) else record.getMessage()
        self.lines.append(f'{record.name}: {message}')


@dc.dataclass(frozen=True, slots=True)
class Built:
    archive: Path
    record: offline_bundle.Record


@dc.dataclass(frozen=True, slots=True)
class Failed:
    error: str
    log_tail: tuple[str, ...]


def serve(request_url: str, token: str, listen: tuple[str, int], collect_within: float) -> bool:
    """Read one request, build its bundle, and serve it until the box confirms. True where the box collected it.

    A failed build answers `/record` with 409 and its error, and exits once that
    answer has been read, because the service keeps the text from its first read.
    """
    answer = bundle_service.request_document(request_url, token)
    request_id, signer = str(answer.get('id', '')), str(answer.get('machine', ''))
    machine = signer if profiles.MACHINE_NAME.problem(signer) == '' else 'unnamed'
    identity = runs.begin(machine, BUILD_VERB)
    sinks.open_log(identity)
    tail = LogTail()
    stdlib_logging.root.addHandler(tail)
    record = runs.start(identity, {'request': request_id})
    watch = runs.Stopwatch()
    log.info(f'building request {request_id} for {signer}, on dotfiles commit {dotfiles_commit() or "(unknown)"}')
    try:
        outcome: Built | Failed = built(answer.get('document'), signer, request_id, record, watch)
    except Exception as failed:
        log.error(f'request {request_id} for {signer} failed: {failed}')
        outcome = Failed(str(failed) or type(failed).__name__, tuple(tail.lines))
    finally:
        stdlib_logging.root.removeHandler(tail)

    try:
        served = Serving(outcome)
        collected = served.until_collected(listen, collect_within)
        detail = outcome.record.name if isinstance(outcome, Built) else outcome.error
        verdict = (
            runs.RowVerdict.COLLECTED
            if collected
            else runs.RowVerdict.FAILED
            if isinstance(outcome, Failed)
            else runs.RowVerdict.UNCOLLECTED
        )
        status = OutcomeStatus.DONE if collected else OutcomeStatus.FAILED
        record.record_outcome(f'bundle-request/{request_id}', str(verdict), str(status), watch.finish(), detail)
        if not collected:
            record.record_issue(f'bundle-request/{request_id}', str(OutcomeStatus.FAILED), detail)
        log.info(f'request {request_id} {verdict}')
        return collected
    finally:
        if isinstance(outcome, Built):
            outcome.archive.unlink(missing_ok=True)
        try:
            runs.write(runs.finish(record))
        except OSError as unwritten:
            log.warning(f'the run record for request {request_id} was not written: {unwritten}')
        logging.configure()
        logging.clear_run()


def built(document: Any, signer: str, request_id: str, record: runs.RunRecord, watch: runs.Stopwatch) -> Built:
    """Check the request document whole, then build the bundle it asks for against the status it carries."""
    found = requested(document, signer)
    request = found.request
    record.flags.update({'entries': list(request.entries), 'arch': str(request.arch), 'dotfiles_commit': request.dotfiles_commit})
    log.info(
        f'asked for {", ".join(request.entries) or "every bundled entry"}, at dotfiles commit {request.dotfiles_commit or "(unknown)"}'
    )
    against = status_file(found.status)
    with watch.step('act'):
        archive = create_bundle.build(
            found.profile, str(request.arch), use_cache=True, against=against, entries=request.entries, request=request_id
        )
    return Built(archive, offline_bundle.described_record(archive))


class Serving:
    """What one build serves, and what has come of serving it.

    `ThreadingHTTPServer` answers each call on its own thread, so each fact
    behind the exit code is an event rather than a field.
    """

    def __init__(self, outcome: Built | Failed) -> None:
        self.outcome = outcome
        self.sent_whole = threading.Event()
        self.received = threading.Event()
        self.done = threading.Event()

    def until_collected(self, listen: tuple[str, int], window: float) -> bool:
        """Serve until the box confirms, or a failure has been read once, or `window` seconds pass.

        At the window a built bundle counts as collected where one transfer sent
        its last byte, because a confirm lost on the way back is still a delivery.
        """
        server = ThreadingHTTPServer(listen, handler_for(self))
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, name='bundle-serve', daemon=True)
        thread.start()
        log.info(f'serving on {listen[0]}:{server.server_port} for up to {int(window)} s')
        try:
            self.done.wait(window)
        finally:
            server.shutdown()
            server.server_close()
        if isinstance(self.outcome, Failed):
            return False
        return self.received.is_set() or self.sent_whole.is_set()


def handler_for(serving: Serving) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self) -> None:
            if self.path == '/record':
                self.answer_record()
            elif self.path == '/archive':
                self.answer_archive()
            else:
                self.answer_json(404, {'error': 'not-found', 'detail': f'this build serves /record and /archive, not {self.path}'})

        def do_POST(self) -> None:
            if self.path != '/received':
                self.answer_json(404, {'error': 'not-found', 'detail': f'this build takes POST /received, not {self.path}'})
                return
            if isinstance(serving.outcome, Failed):
                self.answer_json(409, failure(serving.outcome))
                return
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()
            serving.received.set()
            serving.done.set()

        def answer_record(self) -> None:
            if isinstance(serving.outcome, Failed):
                self.answer_json(409, failure(serving.outcome))
                serving.done.set()
                return
            self.answer_json(200, serving.outcome.record.as_dict())

        def answer_archive(self) -> None:
            if isinstance(serving.outcome, Failed):
                self.answer_json(409, failure(serving.outcome))
                return
            archive = serving.outcome.archive
            size = archive.stat().st_size
            wanted = byte_range(self.headers.get('Range'), size)
            if wanted is None:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            start, end, partial = wanted
            self.send_response(206 if partial else 200)
            self.send_header('Content-Type', 'application/gzip')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(end - start + 1))
            if partial:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            with archive.open('rb') as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = source.read(min(remaining, bundle_service.DOWNLOAD_CHUNK_BYTES))
                    if not chunk:
                        return
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            self.wfile.flush()
            if end == size - 1:
                serving.sent_whole.set()

        def answer_json(self, status: int, body: Mapping[str, Any]) -> None:
            encoded = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:
            log.debug(f'{self.address_string()} {format % args}')

    return Handler


def failure(failed: Failed) -> dict[str, Any]:
    return {'error': failed.error, 'log_tail': list(failed.log_tail)}


RANGE = re.compile(r'^bytes=(\d*)-(\d*)$')


def byte_range(header: str | None, size: int) -> tuple[int, int, bool] | None:
    """The first and last byte a `Range` header asks for, and whether it asked for part. None where nothing it asks for exists.

    One range is honored. A header naming several, or one this cannot read, is
    answered with the whole archive, as RFC 9110 allows.
    """
    found = RANGE.fullmatch(header.strip()) if header else None
    if found is None or not (found[1] or found[2]):
        return 0, size - 1, False
    if not found[1]:
        start = max(size - int(found[2]), 0)
        return (start, size - 1, True) if size else None
    start = int(found[1])
    end = min(int(found[2]), size - 1) if found[2] else size - 1
    if start >= size or end < start:
        return None
    return start, end, True


DURATION = re.compile(r'^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$')


def duration_seconds(text: str) -> float:
    """`30m`, `1h30m`, `45s` or a bare number of seconds, as seconds. ValueError for anything else."""
    if text.isdigit():
        return float(text)
    found = DURATION.fullmatch(text)
    if not text or found is None:
        raise ValueError(f'{text!r} is not a duration such as 30m, 1h30m or 45s')
    hours, minutes, seconds = (int(part or 0) for part in found.groups())
    return float(hours * 3600 + minutes * 60 + seconds)


def listen_address(text: str) -> tuple[str, int]:
    """`:8080` or `host:8080` as the address a server binds. ValueError for anything else."""
    host, colon, port = text.rpartition(':')
    if not colon or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f'{text!r} is not an address such as :8080 or 0.0.0.0:8080')
    return host.strip('[]') or '0.0.0.0', int(port)
