"""One row per resource, which the vocabulary, the engine and the command groups derive from.

A new resource is a row here, its module under `dotfiles/resources/` with an
annotated `RESOURCE` line, and in `commands/resources.py` its `<address>_app` and
one entry in `LEAVES` per verb. The row decides which verbs those are and which
options each takes.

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

    offline: bool
    """Whether every verb takes `--offline`.

    All three or none, because the flag swaps the upstream for the staged bundle. So
    it changes what a verb answers, where a selector narrows what one covers.
    """

    currency: str | None
    """Whom `--refresh` asks what is newest, as its help names them. None where no answer depends on it.

    `plan` and `check` take the flag. An `apply` that reaches the network always asks, so
    it offers no choice. The whole-machine verbs name every source in
    `commands.EVERY_SOURCE`, so a source new to these rows is added there too.
    """

    selectors: tuple[str, ...]
    """The options narrowing what `plan` and `apply` cover, in the order both print them.

    Both, because a scope the write accepts and the read cannot express has no
    rehearsal. `check` takes none: it asks whether anything is wrong, and a logged-out
    CLI belongs to no owner, section or entry.

    `package` is `entry` spelled for `packages`, where every row is a package. The other
    resources reach steps, units and runtimes, so they take `entry`.
    """

    applies: bool
    """Whether there is an `apply`, which takes something in the repo to write.

    `identity`, `auth` and `credentials` have nothing. An identity is personal to one
    machine, so the repo holds no value for it. A login is a browser flow, a password or
    a device code, so an `apply` attempting one would prompt on every headless box. A
    credential helper that will not start is a fault in the machine underneath git. An
    `apply` that did nothing would report success, which reads as a repair that happened.
    So the verb is absent, and typing it is a usage error.
    """


REGISTERED: tuple[RegisteredResource, ...] = (
    RegisteredResource(
        'packages',
        stage=None,
        offline=True,
        currency='GitHub and the package managers',
        selectors=('source', 'owner', 'package'),
        applies=True,
    ),
    RegisteredResource('toolchains', stage=None, offline=True, currency=None, selectors=('entry',), applies=True),
    RegisteredResource('plugins', stage=None, offline=True, currency='each plugin remote', selectors=(), applies=True),
    RegisteredResource('symlinks', stage='SYMLINKS', offline=False, currency=None, selectors=(), applies=True),
    RegisteredResource('env', stage='ENVIRONMENT', offline=False, currency=None, selectors=(), applies=True),
    RegisteredResource('system', stage=None, offline=True, currency='the package managers', selectors=('source', 'entry'), applies=True),
    RegisteredResource('identity', stage='IDENTITY', offline=False, currency=None, selectors=(), applies=False),
    RegisteredResource('auth', stage='AUTH', offline=False, currency=None, selectors=(), applies=False),
    RegisteredResource('credentials', stage='CREDENTIALS', offline=False, currency=None, selectors=(), applies=False),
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
