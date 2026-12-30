"""Masking the secrets in a command's words before a record keeps them.

`processes.run` puts the argv, the answer and the transcript of each `ran` line
through `redacted`. It asks `yields_credential` whether to keep an answer at all.
`timer_reports.run` masks the argv and both streams of the line it returns.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from dotfiles import logging
from dotfiles import settings

log = logging.get_logger('redaction')


@dataclass(frozen=True)
class SecretShape:
    """One row of a `secret-shapes.json`, in the fields a mask reads.

    A match is replaced by its `keep_before` groups, then the mask, then its
    `keep_after` groups. So a URL keeps its scheme, user and host, and a JSON Web
    Key member keeps its name and quotes, while the secret between them goes.
    """

    id: str
    regex: str
    keep_before: tuple[int, ...] = ()
    keep_after: tuple[int, ...] = ()

    def substitution(self, mask: str) -> tuple[re.Pattern[str], str]:
        """The compiled pattern, and the replacement writing the kept groups around `mask`.

        `re.ASCII` because the rows are written for RE2, whose `\\b` and `\\s` are ASCII.
        """

        def kept(groups: tuple[int, ...]) -> str:
            return ''.join(f'\\g<{group}>' for group in groups)

        return re.compile(self.regex, re.ASCII), kept(self.keep_before) + mask + kept(self.keep_after)


SECRET_MASK = '[redacted]'
"""What a masked secret reads as when the compiled rows below do the masking."""

SECRET_SHAPES = (
    SecretShape(
        'private-key',
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----'
        r'(?:(?:Proc-Type|DEK-Info):[^\r\n"\\]*|[A-Za-z0-9+/=]|(?:\r?\n|\\+[nr])[ \t]*)*'
        r'(?:-----END [A-Z ]*PRIVATE KEY-----)?',
    ),
    SecretShape('github-token', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{16,}', keep_before=(1,)),
    SecretShape(
        'github-token-base64',
        r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:Z2h[wv1zy]X|Z2l0aHViX3BhdF)[A-Za-z0-9+/]{20,}={0,2}',
        keep_before=(1,),
    ),
    SecretShape(
        'github-git-auth-header-base64',
        r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(eC1hY2Nlc3MtdG9rZW46)[A-Za-z0-9+/]{20,}={0,2}',
        keep_before=(1, 2),
    ),
    SecretShape('aws-access-key-id', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:AKIA|ASIA)[0-9A-Z]{16}\b', keep_before=(1,)),
    SecretShape(
        'aws-secret-access-key',
        r"""((?:secret_access_key|SECRET_ACCESS_KEY|SecretAccessKey|secretAccessKey)\\*["']?\s*[:=]\s*\\*["']?)[A-Za-z0-9/+]{40,}""",
        keep_before=(1,),
    ),
    SecretShape('aws-session-token', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)IQoJb3JpZ2lu[A-Za-z0-9/+=%]{100,}', keep_before=(1,)),
    SecretShape('slack-token', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:xox[abposr]|xapp-[0-9]+)-[A-Za-z0-9-]{10,}', keep_before=(1,)),
    SecretShape('anthropic-api-key', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)sk-ant-[A-Za-z0-9_-]{20,}', keep_before=(1,)),
    SecretShape('openai-project-key', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)sk-(?:proj-)?[A-Za-z0-9_-]{32,}', keep_before=(1,)),
    SecretShape('openai-legacy-key', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:sk|rk)-[A-Za-z0-9]{20,}', keep_before=(1,)),
    SecretShape('jwt', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)ey[JI][A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+', keep_before=(1,)),
    SecretShape('google-api-key', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)AIza[0-9A-Za-z_-]{35}', keep_before=(1,)),
    SecretShape('stripe-live-key', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)[rs]k_live_[0-9A-Za-z]{24,}', keep_before=(1,)),
    SecretShape('npm-token', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)npm_[A-Za-z0-9]{36}\b', keep_before=(1,)),
    SecretShape('ntfy-token', r'(\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)tk_[A-Za-z0-9_-]{29,}', keep_before=(1,)),
    SecretShape(
        'jwk-private-member',
        r'(\\*"(?:d|p|q|dp|dq|qi|k)\\*"\s*:\s*\\*")'
        r'[A-Za-z0-9_-]*(?:[A-Za-z0-9_-]{20}[A-Z]|[A-Z][A-Za-z0-9_-]{20})[A-Za-z0-9_-]*'
        r'(\\*")',
        keep_before=(1,),
        keep_after=(2,),
    ),
    SecretShape(
        'credential-named-value',
        r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:[A-Z0-9_]*_|PG)?(?:PASSWORD|PASSWD|TOKEN|SECRET|API_KEY)'
        r"""(?:=|:[ \t]+|\\*["'][ \t]*:[ \t]*)\\*")[^"\\$<{\[`\r\n][^"\\`\r\n]{7,}|"""
        r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:[A-Z0-9_]*_|PG)?(?:PASSWORD|PASSWD|TOKEN|SECRET|API_KEY)'
        r"""(?:=|:[ \t]+|\\*["'][ \t]*:[ \t]*)\\*')[^'"\\$<{\[`\r\n][^'"\\`\r\n]{7,}|"""
        r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?:[A-Z0-9_]*_|PG)?(?:PASSWORD|PASSWD|TOKEN|SECRET|API_KEY)'
        r"""(?:=|:[ \t]+))[^\s"'\\$<{\[`][^\s"'\\`]{7,}""",
        keep_before=(1, 2, 3),
    ),
    SecretShape(
        'lowercase-credential-named-value',
        r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|^|--|[^A-Za-z0-9_./-])(?:[a-z0-9_]*_)?(?:password|passwd|token|secret|api_key)'
        r"""(?:=|:[ \t]+|\\*["'][ \t]*:[ \t]*)\\*")[^\s"'\\$<{\[`:()+][^\s"'\\`:]{7,}(\\*")|"""
        r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|^|--|[^A-Za-z0-9_./-])(?:[a-z0-9_]*_)?(?:password|passwd|token|secret|api_key)'
        r"""(?:=|:[ \t]+|\\*["'][ \t]*:[ \t]*)\\*')[^\s"'\\$<{\[`:()+][^\s"'\\`:]{7,}(\\*')""",
        keep_before=(1, 3),
        keep_after=(2, 4),
    ),
    SecretShape(
        'url-signature',
        r'((?:[?&#]|\\+u0026)(?:sig|Signature|X-Amz-Signature|X-Goog-Signature)=)[A-Za-z0-9%+/=_.-]+',
        keep_before=(1,),
    ),
    SecretShape(
        'url-password',
        r'(\b[A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s:/?#@"\\]*:)[^\s/?#"\\\[\]]+(@)',
        keep_before=(1,),
        keep_after=(2,),
    ),
    SecretShape('url-query-token', r'((?:[?&#]|\\+u0026)(?:access_|refresh_)?token=)[A-Za-z0-9._~+/%=-]+', keep_before=(1,)),
    SecretShape('bearer-token', r'((?:\\(?:[nrt]|u[0-9a-fA-F]{4})|\b)(?i:bearer)\s+)[A-Za-z0-9._~+/-]{20,}=*', keep_before=(1,)),
)
"""Token shapes scrubbed from anything a command said before it is recorded, where no shared file is named.

These rows are a copy. Their owner is a `secret-shapes.json` that other tools'
masks read as well, and `SECRET_SHAPES_JSON` names it through the rungs in
`settings.SHARED_PATHS`. Where it names a file, `secret_masks` takes that file's
rows instead, so a shape added there reaches this tool with no release. These are
the default for a machine that keeps no such file. A test walks every row of the
named file against them where one is present, so a row added there and missing
here fails it. Order matters: a row sits above any row that would match part of
what it matches.

The run log leaves the machine, so a credential written here does not stay on the
box that minted it. `gh auth token` is on the default `check` path, so an unredacted
transcript puts a live token in a file that travels.

Shape matching rather than a list of commands that yield secrets: the argv that
prints one is not knowable from here, and `--refresh` alone reaches half a dozen
providers. A shape that stops being current leaks again, which is why
`yields_credential` also drops the answer of an argv naming a credential.

Three doors, not one. A secret reaches the record as the answer, as a failed
command's transcript, or in the argv itself — a token passed as an argument is
recorded whatever the command did with it. All three are scrubbed.
"""

SECRET_SHAPES_FILE = 'SECRET_SHAPES_JSON'
"""The `settings.SHARED_PATHS` name a machine answers with the shared shapes file."""


def shapes_in(document: dict) -> tuple[SecretShape, ...]:
    """The rows of a parsed `secret-shapes.json`, in file order."""
    return tuple(SecretShape(row['id'], row['regex'], tuple(row['keep_before']), tuple(row['keep_after'])) for row in document['shapes'])


@functools.cache
def secret_masks() -> tuple[tuple[re.Pattern[str], str], ...]:
    """Every pattern `redacted` substitutes, and its replacement, read once per process.

    The shared file's rows where `SECRET_SHAPES_JSON` names one, otherwise
    `SECRET_SHAPES`. A named file that cannot be read or parsed falls back too, with
    a warning, because a raise here would stop every command this tool runs.
    """
    found = settings.resolve(SECRET_SHAPES_FILE, settings.read_config())
    if found and Path(found.expanded).is_file():
        try:
            document = json.loads(Path(found.expanded).read_text())
            masks = tuple(shape.substitution(document['mask']) for shape in shapes_in(document))
        except (OSError, ValueError, KeyError, TypeError, re.error) as problem:
            log.warning('secret shapes unreadable, masking with the compiled rows', path=found.expanded, problem=str(problem))
        else:
            log.debug('secret shapes', path=found.expanded, source=found.source, rows=len(masks))
            return masks
    return tuple(shape.substitution(SECRET_MASK) for shape in SECRET_SHAPES)


CREDENTIAL_WORDS = ('token', 'secret', 'password', 'credential', 'apikey', 'api-key')
"""Argv words whose command's output is never recorded, whatever it looks like.

The shapes above cannot know a bespoke format. A command asked for a credential
by name is one whose answer has no diagnostic value worth the risk.
"""


def redacted(text: str) -> str:
    """Replace anything token-shaped, so a record can be read anywhere."""
    for pattern, replacement in secret_masks():
        text = pattern.sub(replacement, text)
    return text


def yields_credential(argv: Sequence[str]) -> bool:
    """Whether this command was asked for a secret, so its answer is dropped."""
    return any(word in part.lower() for part, word in product(argv, CREDENTIAL_WORDS))
