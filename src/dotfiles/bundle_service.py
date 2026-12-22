"""The bundle service protocol's every HTTP call: RFC 9421 HMAC-SHA256 signing and verifying, the box's five calls, and the build's one.

`docs/architecture/offline-bundles.md` § "The bundle service protocol signs each
call per machine under RFC 9421" is what a server checks, in what order. The structured-field reader below covers the RFC 8941 shapes that
`Signature-Input`, `Signature` and `Content-Digest` carry, and refuses decimals,
which none of them uses.

This module is the one HTTP client outside `github_release`'s door. Each call carries
a header made from a secret, the box's signature or the build's bearer token,
which must reach no log line, and the archive download resumes with `Range`.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses as dc
import enum
import hashlib
import hmac
import json
import os
import re
import string
import tempfile
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2

from dotfiles import github_release
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import settings
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

ALGORITHM = 'hmac-sha256'
LABEL = 'req'
CREATED_SKEW_SECONDS = 300
MINIMUM_SECRET_BYTES = 32
MACHINE_NAME = re.compile(profiles.MACHINE_NAME.pattern)
METHODS_WITH_A_BODY = frozenset({'POST'})
"""Every POST covers its body's digest, an empty body included, so no POST's body goes unsigned."""

METHOD = '@method'
PATH = '@path'
CONTENT_DIGEST = 'content-digest'
SECRET_WHITESPACE = b' \t\r\n\x0b\x0c'


class CallRefusal(enum.StrEnum):
    """Why the service refuses a call, in the order the verifier checks them."""

    MALFORMED_SIGNATURE = 'malformed-signature'
    UNCOVERED_COMPONENT = 'uncovered-component'
    KEYID_NOT_A_MACHINE_NAME = 'keyid-not-a-machine-name'
    CREATED_STALE = 'created-stale'
    CREATED_FUTURE = 'created-future'
    UNKNOWN_KEYID = 'unknown-keyid'
    SECRET_TOO_SHORT = 'secret-too-short'
    SIGNATURE_MISMATCH = 'signature-mismatch'
    DIGEST_MISMATCH = 'digest-mismatch'
    MACHINE_MISMATCH = 'machine-mismatch'

    @property
    def status(self) -> int:
        """403 where a machine signed for another's document, 401 where no machine is proven at all."""
        return 403 if self is CallRefusal.MACHINE_MISMATCH else 401


class CallRefused(Exception):
    def __init__(self, reason: CallRefusal, detail: str) -> None:
        super().__init__(f'{reason}: {detail}')
        self.reason = reason
        self.detail = detail


@dc.dataclass(frozen=True, slots=True)
class Call:
    """One HTTP request as its signature sees it: the method, the path without its query, and the body's bytes."""

    method: str
    path: str
    body: bytes = b''


# ─────────────────────────────────────────────────────────────────────────────
# Signing
# ─────────────────────────────────────────────────────────────────────────────


def covered_by_default(method: str) -> tuple[str, ...]:
    """What a call's signature has to cover: its method and path, and its body's digest where the method carries one."""
    return (METHOD, PATH, CONTENT_DIGEST) if method in METHODS_WITH_A_BODY else (METHOD, PATH)


def content_digest(body: bytes) -> str:
    """The RFC 9530 `Content-Digest` value for `body`."""
    return f'sha-256=:{encoded(hashlib.sha256(body).digest())}:'


def key_of(secret: bytes) -> bytes:
    """The HMAC key a signer file holds: its bytes without surrounding ASCII whitespace, so a trailing newline is no part of it."""
    return secret.strip(SECRET_WHITESPACE)


def signed_headers(call: Call, *, keyid: str, secret: bytes, created: int, covered: Sequence[str] | None = None) -> dict[str, str]:
    """The headers that sign `call` as `keyid`: `Content-Digest` where the method carries a body, `Signature-Input` and `Signature`."""
    components = tuple(covered) if covered is not None else covered_by_default(call.method)
    headers = {'Content-Digest': content_digest(call.body)} if call.method in METHODS_WITH_A_BODY else {}
    parameters = InnerList(tuple(Item(name) for name in components), {'created': created, 'keyid': keyid, 'alg': ALGORITHM})
    base = signature_base(component_values(call, components, headers), parameters)
    signature = hmac.new(key_of(secret), base, hashlib.sha256).digest()
    return headers | {
        'Signature-Input': f'{LABEL}={serialized_inner_list(parameters)}',
        'Signature': f'{LABEL}=:{encoded(signature)}:',
    }


def component_values(call: Call, components: Sequence[str], headers: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Each covered component's name and value, `@method` and `@path` from the call and any other from its header."""
    fields = {name.lower(): value for name, value in headers.items()}
    values: list[tuple[str, str]] = []
    for name in components:
        if name == METHOD:
            values.append((name, call.method))
        elif name == PATH:
            values.append((name, call.path or '/'))
        elif name.startswith('@'):
            raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, f'the signature covers {name}, which this service does not derive')
        elif name in fields:
            values.append((name, fields[name].strip(' \t')))
        else:
            raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, f'the signature covers {name}, and the call carries no such header')
    return tuple(values)


def signature_base(values: Sequence[tuple[str, str]], parameters: InnerList) -> bytes:
    """The RFC 9421 signature base: a line per covered component, then the `@signature-params` line, joined by LF."""
    lines = [f'{serialized_string(name)}: {value}' for name, value in values]
    lines.append(f'"@signature-params": {serialized_inner_list(parameters)}')
    try:
        return '\n'.join(lines).encode('ascii')
    except UnicodeEncodeError as unencodable:
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, f'a covered value is not ASCII: {unencodable}') from unencodable


# ─────────────────────────────────────────────────────────────────────────────
# Verifying
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True)
class SignerDirectory:
    """The verifier's secrets, one file per machine named for its `machine:`, as a mounted Kubernetes Secret lays them out."""

    root: Path

    def secret(self, machine: str) -> bytes | None:
        """The file named `machine`, read only where the directory lists it and it resolves inside the directory."""
        if machine not in os.listdir(self.root):
            return None
        path = self.root / machine
        if not path.resolve().is_relative_to(self.root.resolve()) or not path.is_file():
            return None
        return path.read_bytes()


def verified_signer(call: Call, headers: Mapping[str, str], signers: SignerDirectory, *, now: int) -> str:
    """The machine whose secret signed `call`, or `CallRefused` for the first check it fails, in `CallRefusal`'s order."""
    fields = {name.lower(): value for name, value in headers.items()}
    received = signature_of(fields)
    base = signature_base(component_values(call, received.covered, fields), received.parameters)
    uncovered = [name for name in covered_by_default(call.method) if name not in received.covered]
    if uncovered:
        raise CallRefused(CallRefusal.UNCOVERED_COMPONENT, f'a {call.method} has to cover {", ".join(uncovered)}, and this one does not')

    keyid, created = received.keyid, received.created
    if not MACHINE_NAME.fullmatch(keyid):
        raise CallRefused(CallRefusal.KEYID_NOT_A_MACHINE_NAME, f'keyid {keyid!r} is not a machine name, so no signer file is read for it')
    if now - created > CREATED_SKEW_SECONDS:
        raise CallRefused(CallRefusal.CREATED_STALE, f'it was signed {now - created} s ago, past the {CREATED_SKEW_SECONDS} s allowed')
    if created - now > CREATED_SKEW_SECONDS:
        raise CallRefused(
            CallRefusal.CREATED_FUTURE, f'it was signed {created - now} s ahead of this clock, past the {CREATED_SKEW_SECONDS} s allowed'
        )

    secret = signers.secret(keyid)
    if secret is None:
        raise CallRefused(CallRefusal.UNKNOWN_KEYID, f'no signer file is named {keyid}')
    key = key_of(secret)
    if len(key) < MINIMUM_SECRET_BYTES:
        raise CallRefused(
            CallRefusal.SECRET_TOO_SHORT, f'the signer file for {keyid} holds {len(key)} bytes, under the {MINIMUM_SECRET_BYTES} required'
        )
    if not hmac.compare_digest(hmac.new(key, base, hashlib.sha256).digest(), received.value):
        raise CallRefused(CallRefusal.SIGNATURE_MISMATCH, f'the signature does not match the secret for {keyid}')
    if CONTENT_DIGEST in received.covered and not digest_matches(fields[CONTENT_DIGEST], call.body):
        raise CallRefused(CallRefusal.DIGEST_MISMATCH, 'the body does not match the sha-256 digest its Content-Digest names')
    return keyid


def require_own_document(document: Mapping[str, Any], signer: str) -> None:
    """Refuse a request document whose `machine` is not the machine that signed it."""
    named = document.get('machine')
    if named != signer:
        raise CallRefused(CallRefusal.MACHINE_MISMATCH, f'{signer} signed a request document for {named!r}')


@dc.dataclass(frozen=True, slots=True)
class ReceivedSignature:
    """A call's signature, read and its parameters' types checked, with nothing yet verified."""

    parameters: InnerList
    covered: tuple[str, ...]
    keyid: str
    created: int
    value: bytes


def signature_of(fields: Mapping[str, str]) -> ReceivedSignature:
    """Read the call's single signature: its covered components with their parameters, and its bytes."""
    try:
        inputs = parsed_dictionary(fields['signature-input'])
        signatures = parsed_dictionary(fields['signature'])
    except KeyError as missing:
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, f'the call carries no {missing.args[0]} header') from missing
    except StructuredFieldError as unreadable:
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, str(unreadable)) from unreadable
    if len(inputs) != 1 or set(inputs) != set(signatures):
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, 'the call has to carry one signature, under one label in both headers')
    ((label, parameters),) = inputs.items()
    signed = signatures[label]
    if not isinstance(signed, Item) or not isinstance(signed.value, bytes):
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, f'Signature carries {label} as something other than a byte sequence')
    if not isinstance(parameters, InnerList) or not all(isinstance(item.value, str) and not item.params for item in parameters.items):
        raise CallRefused(
            CallRefusal.MALFORMED_SIGNATURE, f'Signature-Input carries {label} as something other than a list of component names'
        )
    names = [item.value for item in parameters.items]
    if len(set(names)) != len(names):
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, 'Signature-Input names one component twice')
    keyid, created, algorithm = (parameters.params.get(name) for name in ('keyid', 'created', 'alg'))
    if not isinstance(keyid, str):
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, 'Signature-Input carries no keyid string')
    if not isinstance(created, int) or isinstance(created, bool):
        raise CallRefused(CallRefusal.MALFORMED_SIGNATURE, 'Signature-Input carries no created integer')
    if algorithm not in (None, ALGORITHM):
        raise CallRefused(
            CallRefusal.MALFORMED_SIGNATURE, f'Signature-Input names alg {algorithm!r}, and this service verifies {ALGORITHM} alone'
        )
    return ReceivedSignature(parameters, tuple(str(name) for name in names), keyid, created, signed.value)


def digest_matches(header: str, body: bytes) -> bool:
    """Whether `Content-Digest` names a sha-256 digest, and it is `body`'s."""
    try:
        named = parsed_dictionary(header).get('sha-256')
    except StructuredFieldError:
        return False
    return isinstance(named, Item) and isinstance(named.value, bytes) and hmac.compare_digest(named.value, hashlib.sha256(body).digest())


# ─────────────────────────────────────────────────────────────────────────────
# RFC 8941 structured fields
# ─────────────────────────────────────────────────────────────────────────────


class StructuredFieldError(ValueError):
    """A header value that does not parse as the RFC 8941 structure it should be."""


@dc.dataclass(frozen=True, slots=True)
class Token:
    value: str


BareItem = bool | int | str | bytes | Token


@dc.dataclass(frozen=True, slots=True)
class Item:
    value: BareItem
    params: Mapping[str, BareItem] = dc.field(default_factory=dict)


@dc.dataclass(frozen=True, slots=True)
class InnerList:
    items: tuple[Item, ...]
    params: Mapping[str, BareItem] = dc.field(default_factory=dict)


KEY_START = frozenset(string.ascii_lowercase + '*')
KEY_CHARACTERS = KEY_START | frozenset(string.digits + '_-.')
TOKEN_START = frozenset(string.ascii_letters + '*')
TOKEN_CHARACTERS = frozenset(string.ascii_letters + string.digits + "!#$%&'*+-.^_`|~:/")
BASE64_CHARACTERS = frozenset(string.ascii_letters + string.digits + '+/=')
LARGEST_INTEGER = 999_999_999_999_999


def parsed_dictionary(text: str) -> dict[str, Item | InnerList]:
    """An RFC 8941 dictionary, each member an item or an inner list."""
    reader = FieldReader(text.strip(' '))
    members: dict[str, Item | InnerList] = {}
    while reader.peek():
        key = reader.key()
        if reader.peek() == '=':
            reader.take()
            members[key] = reader.inner_list() if reader.peek() == '(' else reader.item()
        else:
            members[key] = Item(True, reader.parameters())
        reader.skip(' \t')
        if not reader.peek():
            return members
        if reader.take() != ',':
            raise StructuredFieldError(f'a dictionary member is followed by neither a comma nor the end, in {text!r}')
        reader.skip(' \t')
        if not reader.peek():
            raise StructuredFieldError(f'a dictionary ends in a comma, in {text!r}')
    return members


class FieldReader:
    """A cursor over one header value, reading it by RFC 8941's parsing algorithms."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0

    def peek(self) -> str:
        return self.text[self.at] if self.at < len(self.text) else ''

    def take(self) -> str:
        char = self.peek()
        self.at += 1
        return char

    def skip(self, characters: str) -> None:
        while self.peek() and self.peek() in characters:
            self.at += 1

    def key(self) -> str:
        if not self.peek() or self.peek() not in KEY_START:
            raise StructuredFieldError(f'a key starts with {self.peek()!r}, in {self.text!r}')
        start = self.at
        while self.peek() and self.peek() in KEY_CHARACTERS:
            self.at += 1
        return self.text[start : self.at]

    def parameters(self) -> dict[str, BareItem]:
        found: dict[str, BareItem] = {}
        while self.peek() == ';':
            self.take()
            self.skip(' ')
            key = self.key()
            value: BareItem = True
            if self.peek() == '=':
                self.take()
                value = self.bare_item()
            found[key] = value
        return found

    def item(self) -> Item:
        return Item(self.bare_item(), self.parameters())

    def inner_list(self) -> InnerList:
        self.take()
        items: list[Item] = []
        while self.peek():
            self.skip(' ')
            if self.peek() == ')':
                self.take()
                return InnerList(tuple(items), self.parameters())
            items.append(self.item())
            if self.peek() not in (' ', ')'):
                raise StructuredFieldError(f'an inner list item is followed by neither a space nor a closing parenthesis, in {self.text!r}')
        raise StructuredFieldError(f'an inner list has no closing parenthesis, in {self.text!r}')

    def bare_item(self) -> BareItem:
        char = self.peek()
        if char and char in '-' + string.digits:
            return self.integer()
        if char == '"':
            return self.string()
        if char == ':':
            return self.byte_sequence()
        if char == '?':
            return self.boolean()
        if char and char in TOKEN_START:
            return self.token()
        raise StructuredFieldError(f'no value starts with {char!r}, in {self.text!r}')

    def integer(self) -> int:
        start = self.at
        if self.peek() == '-':
            self.take()
        digits = self.at
        while self.peek() and self.peek() in string.digits:
            self.at += 1
        if not 0 < self.at - digits <= 15:
            raise StructuredFieldError(f'an integer has {self.at - digits} digits, in {self.text!r}')
        if self.peek() == '.':
            raise StructuredFieldError(f'a decimal is no value these headers carry, in {self.text!r}')
        return int(self.text[start : self.at])

    def string(self) -> str:
        self.take()
        characters: list[str] = []
        while True:
            char = self.take()
            if char == '\\':
                escaped = self.take()
                if escaped not in ('"', '\\'):
                    raise StructuredFieldError(f'a string escapes {escaped!r}, in {self.text!r}')
                characters.append(escaped)
            elif char == '"':
                return ''.join(characters)
            elif not char:
                raise StructuredFieldError(f'a string has no closing quote, in {self.text!r}')
            elif not ' ' <= char <= '~':
                raise StructuredFieldError(f'a string holds {char!r}, in {self.text!r}')
            else:
                characters.append(char)

    def token(self) -> Token:
        start = self.at
        self.take()
        while self.peek() and self.peek() in TOKEN_CHARACTERS:
            self.at += 1
        return Token(self.text[start : self.at])

    def byte_sequence(self) -> bytes:
        self.take()
        end = self.text.find(':', self.at)
        if end < 0:
            raise StructuredFieldError(f'a byte sequence has no closing colon, in {self.text!r}')
        written = self.text[self.at : end]
        self.at = end + 1
        if not set(written) <= BASE64_CHARACTERS:
            raise StructuredFieldError(f'a byte sequence holds a character outside base64, in {self.text!r}')
        try:
            return base64.b64decode(written, validate=True)
        except binascii.Error as unreadable:
            raise StructuredFieldError(f'a byte sequence is not base64: {unreadable}') from unreadable

    def boolean(self) -> bool:
        self.take()
        char = self.take()
        if char not in ('0', '1') or not char:
            raise StructuredFieldError(f'a boolean is {char!r} rather than 0 or 1, in {self.text!r}')
        return char == '1'


def serialized_inner_list(inner: InnerList) -> str:
    listed = ' '.join(serialized_bare_item(item.value) + serialized_parameters(item.params) for item in inner.items)
    return f'({listed}){serialized_parameters(inner.params)}'


def serialized_parameters(params: Mapping[str, BareItem]) -> str:
    return ''.join(f';{key}' if value is True else f';{key}={serialized_bare_item(value)}' for key, value in params.items())


def serialized_bare_item(value: BareItem) -> str:
    if isinstance(value, bool):
        return '?1' if value else '?0'
    if isinstance(value, int):
        if abs(value) > LARGEST_INTEGER:
            raise StructuredFieldError(f'{value} is too large for a structured field integer')
        return str(value)
    if isinstance(value, str):
        return serialized_string(value)
    if isinstance(value, bytes):
        return f':{encoded(value)}:'
    return value.value


def serialized_string(value: str) -> str:
    if not all(' ' <= char <= '~' for char in value):
        raise StructuredFieldError(f'{value!r} holds a character a structured field string cannot')
    escaped = value.replace('\\', '\\\\').replace('"', '\\"')
    return f'"{escaped}"'


def encoded(raw: bytes) -> str:
    return base64.b64encode(raw).decode('ascii')


# ─────────────────────────────────────────────────────────────────────────────
# The box's config: which service it asks, and whether an apply may ask unprompted
# ─────────────────────────────────────────────────────────────────────────────

TABLE = 'bundle_service'
URL_KEY = 'url'
REQUEST_FLAG = 'request_bundle_when_blocked_items_are_behind'
FLAGS = (REQUEST_FLAG,)
KEYS = frozenset({URL_KEY, *FLAGS})
RETIRED_TABLE = 'remote'
"""The table that named a file server and its transport. Nothing reads it, and `dotfiles tool-sets check` warns where one is left."""

UNCONFIGURED = f'nothing in config.toml declares a {TABLE} table'
ADVICE = f'declare {TABLE}.{URL_KEY} in config.toml; run: dotfiles config show'
RETIRED_ADVICE = f'nothing reads the {RETIRED_TABLE} table any more; remove it, and name the bundle service as {TABLE}.{URL_KEY}'


@dc.dataclass(frozen=True, slots=True)
class Service:
    """Where this box's bundle requests go, as `[bundle_service]` declares it."""

    url: str
    request_bundle_when_blocked_items_are_behind: bool = False
    """Whether `apply` asks the service for the blocked items it lacks, then waits for the bundle. Off unless declared."""

    from_table: frozenset[str] = frozenset()
    """Which keys the table set, as against this tool's defaults, so `config show` names the layer of each."""

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc

    @property
    def base_path(self) -> str:
        return urlsplit(self.url).path.rstrip('/')

    def absolute(self, path: str) -> str:
        """A path the service answered with, joined to the scheme and host of the configured URL."""
        found = urlsplit(self.url)
        return f'{found.scheme}://{found.netloc}{path}'


@dc.dataclass(frozen=True, slots=True)
class Configured:
    """What config.toml said about the bundle service, and why it could not be read where it could not."""

    service: Service | None = None
    problem: str = ''


def read(config: settings.Config | None = None) -> Configured:
    """What this box declares under `[bundle_service]`, with every fault at once."""
    found = config if config is not None else settings.read_config()
    if found.problem:
        return Configured(problem=found.problem)
    table = found.values.get(TABLE)
    if table is None:
        return Configured()
    if not isinstance(table, dict):
        return Configured(problem=f'{TABLE} must be a table')

    problems = [f'{TABLE}.{key} is not a setting this reads' for key in sorted(set(table) - KEYS)]
    url = table.get(URL_KEY)
    if not isinstance(url, str) or urlsplit(url).scheme not in ('https', 'http') or not urlsplit(url).netloc:
        problems.append(f'{TABLE}.{URL_KEY} must be an http or https URL')
    requesting = table.get(REQUEST_FLAG, False)
    if not isinstance(requesting, bool):
        problems.append(f'{TABLE}.{REQUEST_FLAG} must be true or false')
    if problems:
        return Configured(problem='\n'.join(problems))
    return Configured(Service(str(url), bool(requesting), frozenset(set(table) & KEYS)))


class ServiceUnconfigured(Refusal):
    """A box that names no bundle service, or names one its config cannot parse."""


def require() -> Service:
    found = read()
    if found.problem:
        raise ServiceUnconfigured(f'the {TABLE} table cannot be read\n{found.problem}', advice=ADVICE)
    if found.service is None:
        raise ServiceUnconfigured(UNCONFIGURED, advice=ADVICE)
    return found.service


# ─────────────────────────────────────────────────────────────────────────────
# The box's signing secret
# ─────────────────────────────────────────────────────────────────────────────

SECRET_FILENAME = 'bundle-service-secret'
SET_SECRET = 'dotfiles bundle secret set'
STORE_SECRET = f'place the secret: {SET_SECRET}'


def secret_path() -> Path:
    return paths.state_home() / SECRET_FILENAME


def held_secret() -> bytes:
    """The secret's bytes, or empty where this box holds none it can read."""
    try:
        return secret_path().read_bytes()
    except OSError:
        return b''


def store_secret(value: str) -> Path:
    """Write the secret by rename, from a file `mkstemp` creates at 0600, so no reader meets a wider or partial one."""
    where = secret_path()
    where.parent.mkdir(parents=True, exist_ok=True)
    handle, staged = tempfile.mkstemp(dir=str(where.parent), prefix=f'.{where.name}.')
    try:
        with os.fdopen(handle, 'w') as target:
            target.write(value)
        os.replace(staged, where)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
    return where


# ─────────────────────────────────────────────────────────────────────────────
# The box's five calls
# ─────────────────────────────────────────────────────────────────────────────


class RequestState(enum.StrEnum):
    """A request's state, as `schemas/bundle-request-state.schema.json` names each one."""

    QUEUED = 'queued'
    BUILDING = 'building'
    READY = 'ready'
    COLLECTED = 'collected'
    FAILED = 'failed'
    SUPERSEDED = 'superseded'


WAITED_OUT = frozenset({RequestState.QUEUED, RequestState.BUILDING})
"""A held read waits out these states. It answers any other at once, because the box acts on it."""

ENDED = frozenset({RequestState.COLLECTED, RequestState.FAILED, RequestState.SUPERSEDED})
"""The states that end a request. A request in any other is live, so a newer one from its machine supersedes it."""

HELD_POLL_SECONDS = 25
"""How long the box asks the service to hold a state read, under RFC 7240's `Prefer: wait`."""

POLL_RETRY_BACKOFF_SECONDS = (2, 4, 8)
"""The waits between tries of a call cut by the network, a 502 or a 503. One more try follows the last wait."""

RETRIED_STATUSES = frozenset({502, 503})
TIMEOUT = httpx2.Timeout(60.0, connect=15.0)
"""A read waits past the held poll. When a connect takes this long, the network is not answering."""

DOWNLOAD_CHUNK_BYTES = 1 << 20
REFUSAL_CHARACTERS = 300


class CallEnded(Refusal):
    """A call that ended the request, carrying the ending line and what to do next.

    `advice` is the step that fixes the cause, where one exists. Every ending is
    followed by the line saying to ask again.
    """


class Unanswered(CallEnded):
    """The service did not answer, or answered a 5xx, so the network or the service is at fault."""

    def __init__(self, message: str, *, retried: bool = True) -> None:
        super().__init__(message)
        self.retried = retried
        """Whether a state read or a download tries again: a cut connection, a 502 or a 503, and no other 5xx."""


class SignatureRefused(CallEnded):
    """The service answered 401 or 403, so this box's secret, clock or machine name is at fault."""


class UnexpectedAnswer(CallEnded):
    """The service answered with something the protocol does not say it answers."""


@dc.dataclass(frozen=True, slots=True)
class Client:
    """The box's signed calls to one bundle service, as one machine.

    `clock` and `sleep` are parameters so a test drives the waits without waiting.
    """

    service: Service
    machine: str
    secret: bytes
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep

    def headers(self, method: str, path: str, body: bytes = b'') -> dict[str, str]:
        call = Call(method, path, body)
        signed = signed_headers(call, keyid=self.machine, secret=self.secret, created=int(self.clock()))
        return {'User-Agent': github_release.USER_AGENT, **signed}

    def call(self, method: str, path: str, *, body: bytes = b'', extra: Mapping[str, str] | None = None) -> httpx2.Response:
        """One signed call, with a refusal and an unreached service raised as the ending each is."""
        headers = self.headers(method, path, body) | dict(extra or {})
        if body:
            headers['Content-Type'] = 'application/json'
        try:
            answered = httpx2.request(method, self.service.absolute(path), content=body, headers=headers, timeout=TIMEOUT)
        except httpx2.TransportError as unreached:
            raise self.unanswered(str(unreached) or type(unreached).__name__) from unreached
        self.refuse_on(answered)
        return answered

    def unanswered(self, reason: str, *, retried: bool = True) -> Unanswered:
        return Unanswered(f'the bundle service at {self.service.host} did not answer: {reason}', retried=retried)

    def refuse_on(self, answered: httpx2.Response) -> None:
        """Raise the ending a 401, 403 or 5xx names, and return for any other status."""
        if answered.status_code in (401, 403):
            raise self.refused(answered)
        if answered.status_code >= 500:
            spoken = f'{answered.status_code} {said_by(answered)}'.strip()
            raise self.unanswered(spoken, retried=answered.status_code in RETRIED_STATUSES)

    def refused(self, answered: httpx2.Response) -> SignatureRefused:
        """The ending for a refused signature, read as a clock skew where the service's `Date` is past the allowed skew."""
        skew = clock_skew(answered, self.clock())
        if answered.status_code == 401 and skew is not None and abs(skew) > CREATED_SKEW_SECONDS:
            return SignatureRefused(
                f"the bundle service refused the signature's time, {abs(skew)} s from its own clock",
                advice="set this box's clock, which the signature's created time comes from",
            )
        return SignatureRefused(
            f"the bundle service refused this machine's signature: {said_by(answered)}",
            advice=f'the secret is {paths.under_home(secret_path())} and the key id is the profile machine {self.machine}; {STORE_SECRET}',
        )

    def submit(self, document: Mapping[str, Any]) -> dict[str, Any]:
        """`POST {base}`: send the request document, answering the 202's `{id, state}`."""
        body = json.dumps(document, separators=(',', ':')).encode()
        answered = self.call('POST', self.service.base_path, body=body)
        if answered.status_code != 202:
            raise self.unexpected('POST', answered)
        return self.state_in(answered)

    def live(self) -> list[Any]:
        """`GET {base}`: this machine's live requests, zero or one."""
        answered = self.call('GET', self.service.base_path)
        if answered.status_code != 200:
            raise self.unexpected('GET', answered)
        try:
            found = answered.json()
        except ValueError as unreadable:
            raise UnexpectedAnswer(f'the bundle service answered GET with something other than JSON: {unreadable}') from unreadable
        listed = found.get('requests', found) if isinstance(found, dict) else found
        return listed if isinstance(listed, list) else []

    def retried[T](self, attempt: Callable[[], T]) -> T:
        """`attempt`, tried again after each wait in `POLL_RETRY_BACKOFF_SECONDS` where a cut connection, a 502 or a 503 ends it."""
        for backoff in POLL_RETRY_BACKOFF_SECONDS:
            try:
                return attempt()
            except Unanswered as unanswered:
                if not unanswered.retried:
                    raise
                self.sleep(backoff)
        return attempt()

    def state(self, request_id: str) -> dict[str, Any]:
        """`GET {base}/{id}`: the request's state, held up to `HELD_POLL_SECONDS`."""
        path = f'{self.service.base_path}/{request_id}'
        return self.retried(lambda: self.read_state(path))

    def read_state(self, path: str) -> dict[str, Any]:
        answered = self.call('GET', path, extra={'Prefer': f'wait={HELD_POLL_SECONDS}'})
        if answered.status_code != 200:
            raise self.unexpected('GET', answered)
        return self.state_in(answered)

    def download(self, archive: str, destination: Path, size: int, sha256: str) -> Path:
        """`GET` the archive path a ready state names into `destination`, resuming a cut transfer with `Range`.

        The bytes land in a `.partial` beside the destination. The partial takes
        the destination's name only once its size and sha256 match the record.
        So no unchecked archive sits where `offline_bundle.newest` looks.
        """
        partial = destination.with_name(f'{destination.name}.partial')
        partial.parent.mkdir(parents=True, exist_ok=True)
        for backoff in (*POLL_RETRY_BACKOFF_SECONDS, None):
            held = partial.stat().st_size if partial.exists() else 0
            if held >= size:
                break
            try:
                self.transfer(archive, partial, held)
            except Unanswered as unanswered:
                if backoff is None or not unanswered.retried:
                    raise
                self.sleep(backoff)
        if not partial.exists() or partial.stat().st_size != size:
            got = partial.stat().st_size if partial.exists() else 0
            raise UnexpectedAnswer(f'the archive arrived as {got} bytes, and its record says {size}')
        if not github_release.digests_match(sha256, github_release.sha256_of(partial)):
            partial.unlink()
            raise UnexpectedAnswer(f'{destination.name} does not match the sha256 in its record, so it did not arrive whole')
        partial.replace(destination)
        return destination

    def transfer(self, archive: str, partial: Path, held: int) -> None:
        """One streamed GET of the archive, appending from `held` where the service answers 206."""
        headers = self.headers('GET', archive) | ({'Range': f'bytes={held}-'} if held else {})
        try:
            with httpx2.stream('GET', self.service.absolute(archive), headers=headers, timeout=TIMEOUT) as answered:
                if answered.status_code in RETRIED_STATUSES:
                    raise self.unanswered(f'{answered.status_code} while sending the archive')
                if answered.status_code not in (200, 206):
                    answered.read()
                    self.refuse_on(answered)
                    raise self.unexpected('GET', answered)
                resumed = answered.status_code == 206
                with partial.open('ab' if resumed else 'wb') as written:
                    for chunk in answered.iter_bytes(DOWNLOAD_CHUNK_BYTES):
                        written.write(chunk)
        except httpx2.TransportError as cut:
            raise self.unanswered(f'the archive transfer was cut: {cut or type(cut).__name__}') from cut

    def acknowledge(self, request_id: str) -> None:
        """`POST {base}/{id}/received`: tell the service the archive arrived whole, so the build's run ends."""
        path = f'{self.service.base_path}/{request_id}/received'
        answered = self.retried(lambda: self.call('POST', path))
        if answered.status_code not in (200, 202, 204):
            raise self.unexpected('POST', answered)

    def state_in(self, answered: httpx2.Response) -> dict[str, Any]:
        try:
            found = answered.json()
        except ValueError as unreadable:
            raise UnexpectedAnswer(f'the bundle service answered with something other than JSON: {unreadable}') from unreadable
        if not isinstance(found, dict) or not isinstance(found.get('id'), str) or not isinstance(found.get('state'), str):
            raise UnexpectedAnswer(f'the bundle service answered with no request id and state: {str(found)[:REFUSAL_CHARACTERS]}')
        return found

    def unexpected(self, method: str, answered: httpx2.Response) -> UnexpectedAnswer:
        spoken = f'{answered.status_code} {said_by(answered)}'.strip()
        return UnexpectedAnswer(f'the bundle service at {self.service.host} answered {method} with {spoken}')


def said_by(answered: httpx2.Response) -> str:
    """What a refusal's body says: `error` and `detail` from a JSON body, else its text, cut short."""
    try:
        found = answered.json()
    except ValueError:
        return answered.text.strip()[:REFUSAL_CHARACTERS]
    if isinstance(found, dict) and isinstance(found.get('error'), str):
        detail = found.get('detail')
        return f'{found["error"]}: {detail}' if isinstance(detail, str) and detail else found['error']
    return str(found)[:REFUSAL_CHARACTERS]


def clock_skew(answered: httpx2.Response, now: float) -> int | None:
    """How many seconds this box's clock runs ahead of the service's, from the answer's `Date`, or None where it carries none."""
    stated = answered.headers.get('Date')
    if not stated:
        return None
    try:
        theirs = parsedate_to_datetime(stated).timestamp()
    except (TypeError, ValueError):
        return None
    return round(now - theirs)


def client_for(machine: str, service: Service | None = None) -> Client:
    """A client signing as `machine`, or the ending that names the missing secret."""
    secret = held_secret()
    if not key_of(secret):
        raise SignatureRefused(
            f'this box holds no signing secret at {paths.under_home(secret_path())}, so the bundle service would refuse every call',
            code=ExitCode.ISSUE,
            advice=STORE_SECRET,
        )
    return Client(service or require(), machine, secret)


# ─────────────────────────────────────────────────────────────────────────────
# The build's one call
# ─────────────────────────────────────────────────────────────────────────────


def request_document(url: str, token: str) -> dict[str, Any]:
    """`GET {base}/{id}/document` under the build's own bearer token: `{id, machine, document}`."""
    try:
        answered = httpx2.get(url, headers={'Authorization': f'Bearer {token}', 'User-Agent': github_release.USER_AGENT}, timeout=TIMEOUT)
    except httpx2.TransportError as unreached:
        raise Unanswered(f'{urlsplit(url).netloc} did not answer the request document read: {unreached}') from unreached
    if answered.status_code != 200:
        raise UnexpectedAnswer(f'the request document read answered {answered.status_code} {said_by(answered)}')
    try:
        found = answered.json()
    except ValueError as unreadable:
        raise UnexpectedAnswer(f'the request document read answered with something other than JSON: {unreadable}') from unreadable
    if not isinstance(found, dict):
        raise UnexpectedAnswer('the request document read answered with something other than a JSON object')
    return found
