"""Masking a secret in a command's words, by the compiled rows or by the file a machine names."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from dotfiles import redaction
from dotfiles import settings

# Assembled at runtime rather than written out. A literal with a real token's
# shape is what GitHub push protection blocks, and a fixture file is not worth
# an allowlist entry that would also wave through the next real one.
SHAPES = (
    ('gh' + 'o_', 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'),
    ('gh' + 'p_', 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'),
    ('github' + '_pat_', '11ABCDE0Y0abcdefghij_KLMNOPQRSTUVWXYZ012345'),
    ('xox' + 'b-', '1234567890-abcdefghijklmnop'),
    ('AKI' + 'A', 'IOSFODNN7EXAMPLE'),
)


@pytest.fixture(autouse=True)
def masks_read_afresh() -> Iterator[None]:
    """`secret_masks` reads its file once per process, and a suite is one process."""
    redaction.secret_masks.cache_clear()
    yield
    redaction.secret_masks.cache_clear()


@pytest.fixture
def named_shapes() -> dict:
    """The shapes file this machine names, read the way `secret_masks` reads it."""
    found = settings.resolve(redaction.SECRET_SHAPES_FILE, settings.read_config())
    if not found or not Path(found.expanded).is_file():
        pytest.skip('this machine names no secret-shapes.json')
    return json.loads(Path(found.expanded).read_text())


@pytest.mark.parametrize('prefix, body', SHAPES)
def test_a_token_shape_is_scrubbed(prefix: str, body: str) -> None:
    secret = prefix + body
    assert secret not in redaction.redacted(f'the answer is {secret} today')
    assert '[redacted]' in redaction.redacted(secret)


def test_with_no_shapes_file_named_the_compiled_rows_mask_and_keep_their_groups(no_ambient_answer: Path) -> None:
    url = 'https://deploy:' + 'EXAMPLE-password' + '@git.example.com/repo.git'
    assert redaction.redacted(url) == 'https://deploy:[redacted]@git.example.com/repo.git'


def test_a_named_shapes_file_is_what_masks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {'id': 'widget', 'regex': r'(serial=)\d+', 'keep_before': [1], 'keep_after': [], 'example': '', 'near_miss': ''}
    shapes = tmp_path / 'secret-shapes.json'
    shapes.write_text(json.dumps({'purpose': '', 'mask': '<gone>', 'shapes': [row]}))
    monkeypatch.setenv('DOTFILES_SECRET_SHAPES_JSON', str(shapes))
    assert redaction.redacted('serial=12345') == 'serial=<gone>'


def test_every_row_of_the_named_shapes_file_is_compiled_in(named_shapes: dict) -> None:
    """A machine with no file masks with the compiled rows, so a row added to the file and missing here leaks there."""
    assert named_shapes['mask'] == redaction.SECRET_MASK
    assert redaction.shapes_in(named_shapes) == redaction.SECRET_SHAPES


def test_every_example_in_the_named_shapes_file_is_masked(named_shapes: dict) -> None:
    for row in named_shapes['shapes']:
        masked = redaction.redacted(row['example'])
        assert named_shapes['mask'] in masked, row['id']
        assert masked != row['example'], row['id']


def test_ordinary_output_is_untouched() -> None:
    """A version string and a path must survive, or the record loses the
    diagnostic value the answer field exists for."""
    for answer in ('doit 2.0.0', '/usr/local/go/bin/go', 'converged'):
        assert redaction.redacted(answer) == answer


def test_a_command_asked_for_a_credential_is_recognized() -> None:
    assert redaction.yields_credential(['gh', 'auth', 'token'])
    assert redaction.yields_credential(['bbkt', 'config', 'path', 'token'])
    assert not redaction.yields_credential(['gh', 'auth', 'status'])
    assert not redaction.yields_credential(['go', 'version'])
