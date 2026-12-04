"""The signature vectors that every bundle service signer and verifier passes, made by `bundle_service`'s own signer.

`schemas/bundle-request-signature-vector.schema.json` publishes them as its
`examples`. `schema_text()` writes that file, and `task schemas:write` runs it.
"""

from __future__ import annotations

import dataclasses as dc
import json
from collections.abc import Mapping
from typing import Any

from dotfiles import bundle_service
from dotfiles.bundle_service import Call
from dotfiles.bundle_service import CallRefusal

SCHEMA_ID = 'https://github.com/datapointchris/dotfiles/schemas/bundle-request-signature-vector.schema.json'

NOW = 1764790000
BASE = '/api/v1/bundle-requests'
REQUEST_ID = '019ae5ae-5980-7c3a-9f1e-2b6d4a8c0e17'
MACHINE = 'example-workstation'
SECRET = 'example-signer-secret-of-forty-eight-bytes-or-so\n'
"""A trailing newline, as `openssl rand -base64 48 > file` leaves one, which the key leaves out."""

REQUEST_BODY = json.dumps({'schema_version': 1, 'machine': MACHINE}, separators=(',', ':')).encode()

REFUSAL_MEANINGS: Mapping[CallRefusal, str] = {
    CallRefusal.MALFORMED_SIGNATURE: (
        'Signature-Input or Signature is missing or does not parse, carries other than one signature, names a covered component '
        'twice, lacks a keyid string or a created integer, or names an alg other than hmac-sha256.'
    ),
    CallRefusal.UNCOVERED_COMPONENT: 'The signature leaves out @method or @path, or a POST leaves out content-digest.',
    CallRefusal.KEYID_NOT_A_MACHINE_NAME: "The keyid fails the profile's machine-name pattern, so no signer file is read for it.",
    CallRefusal.CREATED_STALE: 'created is more than 300 s before the verifier clock.',
    CallRefusal.CREATED_FUTURE: 'created is more than 300 s after the verifier clock.',
    CallRefusal.UNKNOWN_KEYID: 'No signer file is named for the keyid.',
    CallRefusal.SECRET_TOO_SHORT: "The keyid's signer file holds under 32 bytes without surrounding whitespace, an empty file included.",
    CallRefusal.SIGNATURE_MISMATCH: "The signature is not the HMAC of the signature base under the keyid's secret.",
    CallRefusal.DIGEST_MISMATCH: "The body is not the one the signed Content-Digest's sha-256 names.",
    CallRefusal.MACHINE_MISMATCH: 'The signature verifies, and the request document in the body names another machine than its keyid.',
}


@dc.dataclass(frozen=True, slots=True)
class Row:
    """One row of the decision table: a call, how it was signed, the verifier's signers, and the refusal, if any."""

    name: str
    call: Call
    keyid: str = MACHINE
    secret: str = SECRET
    created: int = NOW
    signers: Mapping[str, str] = dc.field(default_factory=lambda: {MACHINE: SECRET})
    covered: tuple[str, ...] | None = None
    received_body: bytes | None = None
    refusal: CallRefusal | None = None


POST_REQUEST = Call('POST', BASE, REQUEST_BODY)
HELD_POLL = Call('GET', f'{BASE}/{REQUEST_ID}')

ROWS = (
    Row('a good signature on the request POST', POST_REQUEST),
    Row('a good signature on a held poll, signed exactly 300 s before the verifier clock', HELD_POLL, created=NOW - 300),
    Row('a good signature on the confirm, whose empty body still has its digest covered', Call('POST', f'{BASE}/{REQUEST_ID}/received')),
    Row('a stale created, 301 s before the verifier clock', HELD_POLL, created=NOW - 301, refusal=CallRefusal.CREATED_STALE),
    Row('a created in the future, 301 s after the verifier clock', HELD_POLL, created=NOW + 301, refusal=CallRefusal.CREATED_FUTURE),
    Row(
        'an unknown keyid',
        HELD_POLL,
        keyid='unlisted-workstation',
        secret='a-secret-for-a-machine-the-verifier-does-not-list',
        refusal=CallRefusal.UNKNOWN_KEYID,
    ),
    Row(
        'a keyid that climbs out of the signers directory, signed under the empty key that /dev/null would give',
        HELD_POLL,
        keyid='../../../../dev/null',
        secret='',
        refusal=CallRefusal.KEYID_NOT_A_MACHINE_NAME,
    ),
    Row(
        'a keyid holding a slash',
        HELD_POLL,
        keyid=f'signers/{MACHINE}',
        refusal=CallRefusal.KEYID_NOT_A_MACHINE_NAME,
    ),
    Row('an empty signer file', HELD_POLL, secret='', signers={MACHINE: ''}, refusal=CallRefusal.SECRET_TOO_SHORT),
    Row(
        'a signer file of 31 bytes',
        HELD_POLL,
        secret='thirty-one-bytes-of-signer-text\n',
        signers={MACHINE: 'thirty-one-bytes-of-signer-text\n'},
        refusal=CallRefusal.SECRET_TOO_SHORT,
    ),
    Row(
        'a body that does not match its digest',
        POST_REQUEST,
        received_body=json.dumps({'schema_version': 1, 'machine': MACHINE, 'entries': ['rewritten']}, separators=(',', ':')).encode(),
        refusal=CallRefusal.DIGEST_MISMATCH,
    ),
    Row(
        "a keyid that differs from the document's machine",
        Call('POST', BASE, json.dumps({'schema_version': 1, 'machine': 'other-workstation'}, separators=(',', ':')).encode()),
        refusal=CallRefusal.MACHINE_MISMATCH,
    ),
    Row(
        'a signature made under another secret',
        HELD_POLL,
        secret='another-secret-that-the-verifier-does-not-hold-for-this-box',
        refusal=CallRefusal.SIGNATURE_MISMATCH,
    ),
    Row(
        'a POST whose signature leaves its digest uncovered',
        POST_REQUEST,
        covered=(bundle_service.METHOD, bundle_service.PATH),
        refusal=CallRefusal.UNCOVERED_COMPONENT,
    ),
)


def vector(row: Row) -> dict[str, Any]:
    """One row as the schema's example: what the signer was given, the headers it made, and what the verifier answers."""
    covered = row.covered if row.covered is not None else bundle_service.covered_by_default(row.call.method)
    signed = bundle_service.signed_headers(row.call, keyid=row.keyid, secret=row.secret.encode(), created=row.created, covered=covered)
    headers = {name.lower().replace('-', '_'): value for name, value in signed.items()}
    document: dict[str, Any] = {
        'name': row.name,
        'secret': row.secret,
        'keyid': row.keyid,
        'created': row.created,
        'covered': list(covered),
        'call': {'method': row.call.method, 'path': row.call.path, 'body': row.call.body.decode()},
        'headers': headers,
        'signers': dict(row.signers),
        'now': NOW,
    }
    if row.received_body is not None:
        document['received_body'] = row.received_body.decode()
    if row.refusal is None:
        document['accepts_as'] = row.keyid
    else:
        document['refuses_with'] = {'reason': str(row.refusal), 'status': row.refusal.status}
    return document


def schema() -> dict[str, Any]:
    """The vector schema, its examples made by signing each row."""
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': SCHEMA_ID,
        'title': 'dotfiles bundle request signature vector',
        'description': (
            'One row of the bundle service signature decision table. A signer passes it when signing `call` as `keyid` with '
            '`secret` at `created`, covering `covered`, gives `headers` byte for byte. A verifier passes it when, handed `call` '
            'with `received_body` in place of its body where one is given, `headers`, a signers directory holding `signers` and '
            'the clock `now`, it accepts the call as `accepts_as` or refuses it for `refuses_with`. Where a call carries a body, '
            'the verifier then parses it as a request document and requires its `machine` to be the keyid. The key is the '
            'signer file bytes without surrounding ASCII whitespace.'
        ),
        'type': 'object',
        'required': ['name', 'secret', 'keyid', 'created', 'covered', 'call', 'headers', 'signers', 'now'],
        'additionalProperties': False,
        'properties': {
            'name': {'description': 'The decision-table row this vector covers.', 'type': 'string', 'minLength': 1},
            'secret': {
                'description': 'The secret the signer signed with, as its file holds it, whitespace included.',
                'type': 'string',
            },
            'keyid': {'description': 'The keyid the signer named.', 'type': 'string'},
            'created': {'description': 'The created parameter the signer wrote, in Unix seconds.', 'type': 'integer'},
            'covered': {
                'description': 'The components the signature covers, in order.',
                'type': 'array',
                'items': {'type': 'string', 'minLength': 1},
                'minItems': 1,
                'uniqueItems': True,
            },
            'call': {
                'description': 'The call as the signer sent it.',
                'type': 'object',
                'required': ['method', 'path', 'body'],
                'additionalProperties': False,
                'properties': {
                    'method': {'description': 'The HTTP method.', 'type': 'string', 'enum': ['GET', 'POST']},
                    'path': {'description': 'The path the call names, without a query.', 'type': 'string', 'pattern': '^/'},
                    'body': {'description': 'The body as UTF-8 text, empty where the call sends none.', 'type': 'string'},
                },
            },
            'headers': {
                'description': 'The headers the signer adds, each named for its header in lower case with underscores.',
                'type': 'object',
                'required': ['signature_input', 'signature'],
                'additionalProperties': False,
                'properties': {
                    'content_digest': {'description': 'Content-Digest, present on a POST.', 'type': 'string'},
                    'signature_input': {'description': 'Signature-Input.', 'type': 'string'},
                    'signature': {'description': 'Signature.', 'type': 'string'},
                },
            },
            'received_body': {
                'description': 'The body the verifier is handed in place of the signed one, as a proxy that rewrote it would deliver.',
                'type': 'string',
            },
            'signers': {
                'description': "The verifier's signers directory, each file name a machine and its content that machine's secret.",
                'type': 'object',
                'additionalProperties': {'type': 'string'},
            },
            'now': {'description': 'The verifier clock, in Unix seconds.', 'type': 'integer'},
            'accepts_as': {
                'description': 'The machine the verifier accepts the call from.',
                'type': 'string',
                'pattern': bundle_service.MACHINE_NAME.pattern,
            },
            'refuses_with': {
                'description': 'The first check the call fails, in the order the reasons are listed, and the status the service answers.',
                'type': 'object',
                'required': ['reason', 'status'],
                'additionalProperties': False,
                'properties': {
                    'reason': {
                        'oneOf': [{'const': str(reason), 'description': REFUSAL_MEANINGS[reason]} for reason in CallRefusal],
                    },
                    'status': {'description': '401 where no machine is proven, 403 for a document of another machine.', 'enum': [401, 403]},
                },
            },
        },
        'oneOf': [{'required': ['accepts_as']}, {'required': ['refuses_with']}],
        'examples': [vector(row) for row in ROWS],
    }


def schema_text() -> str:
    """The vector schema as `schemas/bundle-request-signature-vector.schema.json` commits it."""
    return json.dumps(schema(), indent=2, allow_nan=False) + '\n'
