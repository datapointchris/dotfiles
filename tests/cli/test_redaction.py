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


@pytest.mark.parametrize('prefix, body', SHAPES)
def test_a_token_shape_is_scrubbed(prefix: str, body: str) -> None:
    assert redaction.redacted(f'the answer is {prefix}{body} today') == f'the answer is {redaction.SECRET_MASK} today'


def test_ordinary_output_is_untouched() -> None:
    """A version string and a path must survive, or the record loses the
    diagnostic value the answer field exists for."""
    for answer in ('doit 2.0.0', '/usr/local/go/bin/go', 'converged'):
        assert redaction.redacted(answer) == answer


@pytest.mark.parametrize(
    ('named', 'masked'),
    [
        pytest.param(None, 'serial=12345 https://deploy:{mask}@git.example.com', id='no file named'),
        pytest.param('{"mask": ', 'serial=12345 https://deploy:{mask}@git.example.com', id='a file that will not parse'),
        pytest.param(
            json.dumps({'mask': '<gone>', 'shapes': [{'id': 'widget', 'regex': r'(serial=)\d+', 'keep_before': [1], 'keep_after': []}]}),
            'serial=<gone> https://deploy:EXAMPLE-password@git.example.com',
            id='a file of its own rows',
        ),
    ],
)
def test_the_shapes_file_a_machine_names_masks_in_place_of_the_compiled_rows(
    named: str | None, masked: str, tmp_path: Path, no_ambient_answer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if named is not None:
        shapes = tmp_path / 'secret-shapes.json'
        shapes.write_text(named)
        monkeypatch.setenv('DOTFILES_SECRET_SHAPES_JSON', str(shapes))

    said = redaction.redacted('serial=12345 https://deploy:' + 'EXAMPLE-password' + '@git.example.com')

    assert said == masked.format(mask=redaction.SECRET_MASK)


def test_every_row_of_the_named_shapes_file_is_compiled_in() -> None:
    """A machine with no file masks with the compiled rows, so a row added to the file and missing here leaks there."""
    found = settings.resolve(redaction.SECRET_SHAPES_FILE, settings.read_config())
    if not found or not Path(found.expanded).is_file():
        pytest.skip('this machine names no secret-shapes.json')
    named = json.loads(Path(found.expanded).read_text())

    assert named['mask'] == redaction.SECRET_MASK
    assert redaction.shapes_in(named) == redaction.SECRET_SHAPES
