"""One row per resource, which the vocabulary, the engine and the command groups derive from.

A new resource is a row here, its module under `dotfiles/resources/` with an
annotated `RESOURCE` line, and its `<address>_app` in `commands/resources.py`.

**Imports nothing heavy.** `vocabulary` reads the rows, and every command imports
`vocabulary`, so a stage is held as its name rather than as a `plan.Stage`.
"""

from __future__ import annotations

import dataclasses as dc


@dc.dataclass(frozen=True, slots=True)
class RegisteredResource:
    """What the rest of the package has to know about a resource before importing it."""

    address: str
    """The word a caller types, and the name of its module under `dotfiles/resources/`."""

    stage: str | None
    """The `plan.Stage` its changes sit at, by name. None where its providers in `registry` state one."""


REGISTERED: tuple[RegisteredResource, ...] = (
    RegisteredResource('packages', stage=None),
    RegisteredResource('toolchains', stage=None),
    RegisteredResource('plugins', stage=None),
    RegisteredResource('symlinks', stage='SYMLINKS'),
    RegisteredResource('env', stage='ENVIRONMENT'),
    RegisteredResource('system', stage=None),
    RegisteredResource('identity', stage='IDENTITY'),
    RegisteredResource('auth', stage='AUTH'),
    RegisteredResource('credentials', stage='CREDENTIALS'),
)
"""Every addressable part of the machine, in the order rows are measured and printed.

**Not the convergence order, and it cannot be.** Ordering *work* is
`plan.Stage`, because the chain interleaves these names: toolchains → packages
→ toolchains → packages → plugins → symlinks → plugins → system. No sequence of
resource names expresses that, so a walk sorts on the stage and this tuple
decides only who is asked first and whose row prints above whose.

`auth` and `credentials` are last because both can only be asked once every other
has had its say: a login is a question about a tool that is already installed,
and a credential helper is a question about a git configuration that is already
deployed. `credentials` follows `auth` because it is the narrower of the two —
`auth` covers whatever the manifest declares, while this one covers only what the
include chain happened to resolve to.

A dependency stated here would therefore be a dependency nothing enforces, which
is worse than none: it reads as a guarantee.
"""
