"""A deployed file whose source ends in `.tmpl`, written with this machine's values in it.

Everything else this repo deploys is the same bytes on every machine that
selects it, so a link carries it. A server on the machine's own network is
something only the machine knows. A file naming it cannot be a link without
the repo carrying the value, and the repo is public. Where the program reading
the file takes the value from its environment or from an included file, the
value goes there and the file stays a link. A template is for a program that
reads one file in every process that starts it, including the ones that never
sourced a shell profile.

A placeholder's value is a `required:` entry in `install/flags.yml`, answered
below the OVERRIDES marker in `~/.env`. That entry is what makes `dotfiles check`
name an unset value. Rendering never writes a file with a placeholder left
unfilled: an unset value is a finding, and the target stays as it was.

`string.Template` syntax: `${NAME}` or `$NAME` is a placeholder and `$$` is a
literal dollar sign. The rendered file is written at mode 600, because its
values come from the file that holds this machine's secrets.
"""

from __future__ import annotations

import dataclasses as dc
import json
import os
import re
import string
import tempfile
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path

from dotfiles import paths
from dotfiles.processes import Output
from dotfiles.processes import run

SUFFIX = '.tmpl'

MODE = 0o600


def is_template(path: Path) -> bool:
    return path.suffix == SUFFIX


def deployed_as(relative: Path) -> Path:
    """Where a source file lands, relative to its tree's destination."""
    return relative.with_suffix('') if is_template(relative) else relative


@dc.dataclass(frozen=True, slots=True)
class Rendering:
    """A template's text with this machine's values in it, or the names that stopped it."""

    text: str
    unset: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.unset


def placeholders(source: Path) -> tuple[str, ...]:
    return tuple(string.Template(source.read_text()).get_identifiers())


def malformed(source: Path) -> str:
    """Why the template cannot be filled whatever the values, empty when it can.

    A `$` followed by neither a name, a brace nor a second `$` is the case.
    `substitute` raises on it, so the declaration check reports it before any
    machine renders.
    """
    template = string.Template(source.read_text())
    if template.is_valid():
        return ''
    return 'a $ that is neither a placeholder nor escaped as $$'


def render(source: Path, values: Mapping[str, str]) -> Rendering:
    """The file this machine should hold, or every placeholder nothing answered.

    An empty value counts as unset, as it does on the env row, so both rows name it.
    """
    template = string.Template(source.read_text())
    unset = tuple(name for name in template.get_identifiers() if not values.get(name))
    if unset:
        return Rendering('', unset)
    return Rendering(template.substitute({name: values[name] for name in template.get_identifiers()}))


def is_rendering_of(source: Path, text: str) -> bool:
    """Whether the text is this template, as it stands or as any commit held it, filled in with any values at all.

    A rendered file is a regular file, so this is what tells this manager's output
    from somebody's file: the template's literal text, with each placeholder
    matching anything on one line. A rendering made with an earlier value matches.
    So does a hand edit that changes only the text where a placeholder stands, and
    the next `apply` overwrites it. Any other edit does not match.

    A machine holds the rendering of the version it last applied. An edit to the
    template's literal text would otherwise turn that file into somebody's on
    every machine at once, so each committed version is tried after the current one.
    """
    return any(fits(held, text) for held in texts_held(source))


def texts_held(source: Path) -> Iterator[str]:
    """The template's text as it stands, then as each commit touching it held it, newest first."""
    yield source.read_text()
    yield from texts_committed(source.parent, Path(source.name))


def texts_committed(directory: Path, path: Path) -> Iterator[str]:
    """The file at `path`, relative to `directory`, as each commit touching it held it, newest first.

    Nothing is read from the working tree, so this answers for a template the repo
    has deleted. The commit that deleted it holds no text and yields nothing.
    """
    revisions = run(['git', '-C', str(directory), 'rev-list', 'HEAD', '--', str(path)], output=Output.QUIET)
    for revision in revisions.stdout.split() if revisions.ok else ():
        shown = run(['git', '-C', str(directory), 'show', f'{revision}:./{path}'], output=Output.QUIET)
        if shown.ok:
            yield shown.stdout


def deleted(repo: Path, trees: Iterable[str]) -> tuple[Path, ...]:
    """Every template under these trees that a commit deleted and the repo does not carry again, relative to the repo.

    `--no-renames`, so a template moved elsewhere counts as deleted from where it
    was. Its old target is only left behind where nothing deploys there now, and
    the caller decides that. A repo with no history answers with nothing, and a
    shallow clone with only the deletions its history reaches.
    """
    pathspecs = [f'{tree}/*{SUFFIX}' for tree in trees]
    head = run(['git', '-C', str(repo), 'rev-parse', '--verify', '-q', 'HEAD'], output=Output.QUIET)
    if not head.ok:
        return ()
    names = deletions_up_to(repo, head.stdout.strip(), pathspecs)
    return tuple(path for path in (Path(name) for name in names) if not (repo / path).exists())


def deletions_up_to(repo: Path, commit: str, pathspecs: list[str]) -> list[str]:
    """Each path under the pathspecs that any commit up to `commit` deleted, newest first.

    A commit fixes the whole history behind it, so the answer for one never
    changes, whichever checkout asks. It is cached keyed by the commit and the
    pathspecs. A later commit descending from the cached one logs only the
    commits between the two. Any other commit logs the whole history, which
    grows with every commit.
    """
    cached = cached_deletions(pathspecs)
    if cached is not None:
        base, names = cached
        if base == commit:
            return names
        descends = run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', base, commit], output=Output.QUIET)
        newer = logged_deletions(repo, f'{base}..{commit}', pathspecs) if descends.ok else None
        if newer is not None:
            return remember_deletions(commit, pathspecs, [*newer, *names])
    logged = logged_deletions(repo, commit, pathspecs)
    return [] if logged is None else remember_deletions(commit, pathspecs, logged)


def logged_deletions(repo: Path, revisions: str, pathspecs: list[str]) -> list[str] | None:
    """The paths the commits in `revisions` deleted, newest first, or None where git could not answer."""
    log = run(
        ['git', '-C', str(repo), 'log', '-z', '--diff-filter=D', '--no-renames', '--name-only', '--format=', revisions, '--', *pathspecs],
        output=Output.QUIET,
    )
    if not log.ok:
        return None
    return [name.strip('\n') for name in log.stdout.split('\0') if name.strip('\n')]


def deletions_cache() -> Path:
    """Where the deleted paths are cached. A call rather than a constant, so `$XDG_CACHE_HOME` redirects it."""
    return paths.cache_home() / 'deleted-templates.json'


def cached_deletions(pathspecs: list[str]) -> tuple[str, list[str]] | None:
    """The cached commit and the paths deleted up to it, where the cache was built for these pathspecs."""
    try:
        payload = json.loads(deletions_cache().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get('pathspecs') != pathspecs:
        return None
    commit, names = payload.get('commit'), payload.get('deleted')
    if not isinstance(commit, str) or not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return None
    return commit, names


def remember_deletions(commit: str, pathspecs: list[str], names: list[str]) -> list[str]:
    """Cache the paths deleted up to `commit`, and return them with repeats dropped.

    A cache that cannot be written costs the next run a full log and nothing
    else, so a failed write is passed over. The write is one rename, so two
    runs writing at once leave one whole file.
    """
    unique = list(dict.fromkeys(names))
    target = deletions_cache()
    staged: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, staged = tempfile.mkstemp(dir=str(target.parent), prefix=f'.{target.name}.')
        with os.fdopen(handle, 'w') as staging:
            json.dump({'commit': commit, 'pathspecs': pathspecs, 'deleted': unique}, staging)
        os.replace(staged, target)
    except OSError:
        if staged is not None:
            Path(staged).unlink(missing_ok=True)
    return unique


def was_rendering_of(repo: Path, path: Path, text: str) -> bool:
    """Whether the text is the template once at `path` in the repo, as any commit held it, filled in with any values at all."""
    return any(fits(held, text) for held in texts_committed(repo, path))


def fits(template_text: str, text: str) -> bool:
    """Whether the text is this template text with each placeholder filled by anything on one line.

    A template text with an invalid `$` has no renderings, so nothing fits it.
    """
    pieces: list[str] = []
    end = 0
    for found in string.Template.pattern.finditer(template_text):
        pieces.append(re.escape(template_text[end : found.start()]))
        if found.group('escaped') is not None:
            pieces.append(re.escape('$'))
        elif found.group('invalid') is not None:
            return False
        else:
            pieces.append(r'[^\n]*')
        end = found.end()
    pieces.append(re.escape(template_text[end:]))
    return re.fullmatch(''.join(pieces), text) is not None


def write(target: Path, text: str) -> None:
    """Replace the target with this text in one rename, at `MODE`.

    The rename replaces a symlink at the target rather than writing through it.
    A link left from deploying the file by link points into the repo, and
    writing through it would put this machine's values into the checkout.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, staged = tempfile.mkstemp(dir=str(target.parent), prefix=f'.{target.name}.')
    try:
        with os.fdopen(handle, 'w') as staging:
            staging.write(text)
        os.chmod(staged, MODE)
        os.replace(staged, target)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
