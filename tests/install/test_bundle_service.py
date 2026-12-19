"""The bundle service protocol's published schemas, and the signer and verifier that its vectors pin.

The vectors are the contract another language's signer and verifier are held to,
so each one runs here through the real signer and a real signers directory on
disk. A verifier that reads a file before checking the keyid fails the traversal
row with the wrong reason rather than passing it.
"""

from __future__ import annotations

import base64
import dataclasses as dc
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from reference_bundle_service import PUBLISHED
from reference_bundle_service import SCHEMAS
from reference_bundle_service import validator

from dotfiles import bundle_request_signature_vectors as vectors
from dotfiles import bundle_requests
from dotfiles import bundle_service
from dotfiles import coordinates as axes
from dotfiles import offline_bundle
from dotfiles import profile
from dotfiles import publishing
from dotfiles import status
from dotfiles.providers import bundle
from dotfiles.results import Lens

PROTOCOL = ('bundle-request', 'bundle-request-state', 'bundle-record', 'bundle-request-signature-vector')


# ─────────────────────────────────────────────────────────────────────────────
# The schemas, each carrying its examples, so a byte copy elsewhere carries them too
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize('name', PROTOCOL)
def test_each_protocol_schema_passes_its_metaschema_and_holds_examples_it_accepts(name: str) -> None:
    schema = PUBLISHED[f'{name}.schema.json']
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema['$id'] == f'https://github.com/datapointchris/dotfiles/schemas/{name}.schema.json'
    assert schema['examples']
    for example in schema['examples']:
        validator(name).validate(example)


@pytest.mark.parametrize(
    'answer',
    [
        {'state': 'queued', 'archive': f'/api/v1/bundle-requests/{vectors.REQUEST_ID}/archive'},
        {'state': 'ready', 'archive': f'/api/v1/bundle-requests/{vectors.REQUEST_ID}/archive'},
        {'state': 'failed', 'log_tail': []},
        {'state': 'collected', 'error': 'the run was dropped', 'log_tail': []},
    ],
    ids=['queued with an archive', 'ready with no record', 'failed with no error', 'collected with an error'],
)
def test_the_state_schema_refuses_an_answer_whose_fields_belong_to_another_state(answer: dict[str, Any]) -> None:
    with pytest.raises(jsonschema.ValidationError):
        validator('bundle-request-state').validate({'id': vectors.REQUEST_ID, 'machine': vectors.MACHINE} | answer)


def machine_patterns(node: Any) -> list[str]:
    """The pattern of every property named `machine`, anywhere in a schema."""
    found: list[str] = []
    children: list[Any] = []
    if isinstance(node, list):
        children = node
    elif isinstance(node, dict):
        named = node.get('properties', {}).get('machine', {})
        found = [named['pattern']] if isinstance(named, dict) and 'pattern' in named else []
        children = list(node.values())
    else:
        return []
    for child in children:
        found.extend(machine_patterns(child))
    return found


def test_each_fact_the_hand_written_schemas_copy_is_what_the_python_owning_it_holds() -> None:
    request = PUBLISHED['bundle-request.schema.json']
    record_file = PUBLISHED['bundle-record.schema.json']['properties']
    record = PUBLISHED['bundle-record.schema.json']['$defs']['BundleDescription']['properties']
    state = PUBLISHED['bundle-request-state.schema.json']['properties']['state']
    status_document = request['$defs']['StatusDocument']['properties']
    patterns = set(machine_patterns([PUBLISHED[f'{name}.schema.json'] for name in PROTOCOL]))
    assert patterns == {profile.MACHINE_NAME.pattern}
    assert request['properties']['arch']['enum'] == [str(arch) for arch in axes.Arch]
    fields = dc.fields(bundle_requests.Request)
    assert set(request['required']) == {field.name for field in fields if field.default is dc.MISSING} | {'status', 'profile'}
    assert {field.name for field in fields} <= set(request['properties'])
    assert request['$defs']['StatusDocument']['required'] == list(bundle_requests.STATUS_REQUIRED)
    assert request['$defs']['Resource']['required'] == list(bundle_requests.RESOURCE_REQUIRED)
    assert status_document['version']['const'] == status.VERSION
    assert status_document['verb']['enum'] == [str(lens) for lens in Lens]
    assert status_document['written_by']['pattern'] == publishing.DISCRIMINATOR.pattern
    assert [branch['const'] for branch in state['oneOf']] == [str(member) for member in bundle_service.RequestState]
    assert record_file['name']['pattern'] == bundle_requests.RECORD_NAME.pattern
    assert record_file['sha256']['pattern'] == bundle_requests.SHA256.pattern
    assert record['version']['const'] == bundle.VERSION
    assert [branch['const'] for branch in record['completeness']['oneOf']] == [str(kind) for kind in bundle.Completeness]


def test_the_record_publishing_writes_is_one_the_record_schema_accepts() -> None:
    record = offline_bundle.Record(
        'dotfiles-offline-v20251203T192712Z-example-workstation-linux-x86_64-sparse.tar.gz',
        1,
        '0' * 64,
        bundle.Description(
            created='2025-12-03T19:27:12Z',
            machine='example-workstation',
            platform='linux/x86_64',
            completeness=bundle.Completeness.SPARSE,
            built_from='dotfiles-status-v20251203T192640Z-example-workstation-5d41402a.json',
            built_for='5d41402a',
            current={'binary/fd': '10.2.0'},
            requested=('ripgrep',),
            left_out=('packages/fd',),
            request=vectors.REQUEST_ID,
            unstaged={'bat': 'the release names no asset for linux/x86_64'},
        ),
    )
    validator('bundle-record').validate(record.as_dict())


# ─────────────────────────────────────────────────────────────────────────────
# The signature decision table, run over the vector schema's examples
# ─────────────────────────────────────────────────────────────────────────────


def test_the_committed_vectors_are_what_the_signer_makes() -> None:
    written = (SCHEMAS / 'bundle-request-signature-vector.schema.json').read_text()
    assert written == vectors.schema_text(), 'the signature vectors are stale: run `task schemas:write`'


def test_the_signature_base_and_its_hmac_reproduce_rfc_9421_appendix_b_2_5() -> None:
    secret = base64.b64decode('uzvJfB4u3N0Jy4T7NZ75MDVcr8zSTInedJtkgcu46YW4XByzNJjxBdtjUkdJPBtbmHhIDi6pcl8jsasjlTMtDQ==')
    parameters = bundle_service.parsed_dictionary(
        'sig-b25=("date" "@authority" "content-type");created=1618884473;keyid="test-shared-secret"'
    )['sig-b25']
    assert isinstance(parameters, bundle_service.InnerList)
    values = (('date', 'Tue, 20 Apr 2021 02:07:55 GMT'), ('@authority', 'example.com'), ('content-type', 'application/json'))
    signed = hmac.new(secret, bundle_service.signature_base(values, parameters), hashlib.sha256).digest()
    assert bundle_service.encoded(signed) == 'pxcQw6G3AjtMBQjwo8XzkZf/bws5LelbaMk5rGIGtE8='


VECTORS = PUBLISHED['bundle-request-signature-vector.schema.json']['examples']


@pytest.mark.parametrize('vector', VECTORS, ids=[vector['name'] for vector in VECTORS])
def test_the_signer_reproduces_each_vector_and_the_verifier_reaches_its_verdict(vector: dict[str, Any], tmp_path: Path) -> None:
    call = bundle_service.Call(vector['call']['method'], vector['call']['path'], vector['call']['body'].encode())
    signed = bundle_service.signed_headers(
        call, keyid=vector['keyid'], secret=vector['secret'].encode(), created=vector['created'], covered=vector['covered']
    )
    assert {name.lower().replace('-', '_'): value for name, value in signed.items()} == vector['headers']

    signers = tmp_path / 'signers'
    signers.mkdir()
    for machine, secret in vector['signers'].items():
        (signers / machine).write_text(secret)
    received = bundle_service.Call(call.method, call.path, vector.get('received_body', vector['call']['body']).encode())
    headers = {name.replace('_', '-'): value for name, value in vector['headers'].items()}
    try:
        signer = bundle_service.verified_signer(received, headers, bundle_service.SignerDirectory(signers), now=vector['now'])
        if received.body:
            bundle_service.require_own_document(json.loads(received.body), signer)
    except bundle_service.CallRefused as refused:
        assert {'reason': str(refused.reason), 'status': refused.reason.status} == vector.get('refuses_with')
    else:
        assert signer == vector.get('accepts_as')


def test_each_row_failing_two_checks_expects_the_refusal_listed_first() -> None:
    order = list(bundle_service.CallRefusal)
    pinned = [(row.refusal, row.also_fails) for row in vectors.ROWS if row.refusal and row.also_fails]
    assert pinned
    assert all(order.index(earlier) < order.index(later) for earlier, later in pinned)


def test_a_covered_header_that_is_not_ascii_is_malformed_before_a_stale_unknown_keyid_is_looked_at(tmp_path: Path) -> None:
    covered = '("@method" "@path" "x-note");created=1;keyid="unlisted-workstation";alg="hmac-sha256"'
    headers = {'Signature-Input': f'req={covered}', 'Signature': 'req=:AAAA:', 'X-Note': 'café'}
    with pytest.raises(bundle_service.CallRefused) as refused:
        bundle_service.verified_signer(
            bundle_service.Call('GET', vectors.BASE), headers, bundle_service.SignerDirectory(tmp_path), now=vectors.NOW
        )
    assert refused.value.reason is bundle_service.CallRefusal.MALFORMED_SIGNATURE


def test_the_vectors_cover_every_refusal() -> None:
    reasons = {vector['refuses_with']['reason'] for vector in VECTORS if 'refuses_with' in vector}
    assert reasons == {str(reason) for reason in bundle_service.CallRefusal} - {str(bundle_service.CallRefusal.MALFORMED_SIGNATURE)}
