"""Sign and verify a bundle service call under RFC 9421 HTTP Message Signatures, with HMAC-SHA256.

`docs/architecture/offline-bundles.md` § "The bundle service protocol signs each
call per machine under RFC 9421" is what a server checks, in what order. The structured-field reader below covers the RFC 8941 shapes that
`Signature-Input`, `Signature` and `Content-Digest` carry, and refuses decimals,
which none of them uses.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses as dc
import enum
import hashlib
import hmac
import os
import re
import string
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dotfiles import profile as profiles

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
    values = component_values(call, received.covered, fields)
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
    if not hmac.compare_digest(hmac.new(key, signature_base(values, received.parameters), hashlib.sha256).digest(), received.value):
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
