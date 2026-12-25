"""Every upstream this package reads over HTTP, answered by one fake at `httpx2`'s transport.

The `upstreams` fixture in `tests/conftest.py` puts `answer` where the socket would
be. So `github_release.request`, `revalidate` and `carries` run for real above it, with
the status, the headers and the redirects a real host sends.

A plain module and not a `conftest.py`, for the reason `spies.py` gives.
"""

from __future__ import annotations

import dataclasses as dc
import hashlib
import json
import re
import urllib.parse
from collections.abc import Iterable
from collections.abc import Mapping
from typing import Any

import httpx2

from dotfiles import crates_io

API = 'api.github.com'
ASSET_CDN = 'https://objects.githubusercontent.com/github-production-release-asset'
CHECKSUMS = 'checksums.txt'
WRONG_DIGEST = '0' * 64
UNTRUSTED = '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1028)'
"""What `httpx2` carries out of a handshake with a certificate no trusted CA signed, in OpenSSL's words."""


@dc.dataclass
class Release:
    """One release, holding what GitHub says about it and the bytes of each asset."""

    assets: dict[str, bytes]
    described: dict[str, Any]


@dc.dataclass
class FakeUpstreams:
    """GitHub, its asset CDN, crates.io, and any other host a test names a URL on.

    A fake and never a recording. Each rule here is a way a caller can be wrong that a
    canned answer cannot express:

    - a checksum is computed from the bytes served, so a caller's comparison is a real one
    - whatever nothing published is a 404, so a wrong URL fails rather than reading a blank
    - a download redirects to the CDN, which refuses a request carrying a GitHub credential
    - an answer carries an `ETag`, and offering that `ETag` back earns a 304
    """

    down: set[str] = dc.field(default_factory=set)
    """Hosts that refuse a connection."""

    failing: set[str] = dc.field(default_factory=set)
    """Hosts that answer every request with a 502."""

    intercepted: set[str] = dc.field(default_factory=set)
    """Hosts behind a TLS-intercepting proxy whose certificate this machine does not trust."""

    asked: list[str] = dc.field(default_factory=list)
    """Every URL a run requested, in order, redirects included."""

    requests: list[httpx2.Request] = dc.field(default_factory=list)
    """The same requests whole, for a test about a method or a header."""

    tampered: set[str] = dc.field(default_factory=set)
    """Asset names whose published checksum will not match the bytes served. Read when a release is published."""

    flaky: dict[str, int] = dc.field(default_factory=dict)
    """URL to the number of times it refuses before it starts answering."""

    gone: set[str] = dc.field(default_factory=set)
    """URLs that answer 410, as the Go module proxy does for a path it no longer serves."""

    private: set[str] = dc.field(default_factory=set)
    """Repos whose API answers only a credential, and whose browser URLs answer nobody."""

    rate_limit_spent: bool = False
    """Whether GitHub's API refuses every call until the hour turns."""

    releases: dict[str, dict[str, Release]] = dc.field(default_factory=dict)
    """Repo to its releases by tag, oldest first."""

    tags: dict[str, list[str]] = dc.field(default_factory=dict)
    plain: dict[str, bytes] = dc.field(default_factory=dict)

    uploads: list[tuple[dict[str, Any], bytes]] = dc.field(default_factory=list)
    """Every asset's description and bytes. An asset's id is its place here."""

    def publish_release(
        self,
        repo: str,
        tag: str,
        assets: Mapping[str, bytes] | None = None,
        *,
        checksums: bool = True,
        digests: bool = True,
        draft: bool = False,
        prerelease: bool = False,
    ) -> None:
        """One release, newer than every other its repo holds, with a `checksums.txt` derived from its assets.

        `assets` maps each asset's name to its bytes. It is one mapping rather than a
        keyword per asset, so no asset name can land on a flag below.

        `checksums=False` leaves that file out, and an asset named `checksums.txt` is
        served in its place. `digests=False` is a release uploaded before GitHub computed
        a digest per asset. A repo offers no checksum at all only with both.
        """
        files = dict(assets or {})
        published = {name: WRONG_DIGEST if name in self.tampered else sha256(body) for name, body in files.items()}
        if checksums and files:
            listed = ''.join(f'{digest}  {name}\n' for name, digest in published.items())
            files = {CHECKSUMS: listed.encode(), **files}
        described = []
        for name, body in files.items():
            asset = {
                'id': len(self.uploads),
                'name': name,
                'size': len(body),
                'digest': f'sha256:{published.get(name, sha256(body))}' if digests else None,
                'browser_download_url': f'https://github.com/{repo}/releases/download/{tag}/{name}',
            }
            self.uploads.append((asset, body))
            described.append(asset)
        held = self.releases.setdefault(repo, {})
        held.pop(tag, None)
        held[tag] = Release(files, {'tag_name': tag, 'draft': draft, 'prerelease': prerelease, 'assets': described})

    def publish_tags(self, repo: str, *tags: str) -> None:
        """Tags with no release behind them, which is all `aws/aws-cli` and `git/git` publish."""
        self.tags.setdefault(repo, []).extend(tags)

    def publish_crate(self, name: str, version: str) -> None:
        """One crate's index file on crates.io, holding the one version."""
        self.serve(crates_io.index_url(name), json.dumps({'name': name, 'vers': version, 'yanked': False}).encode() + b'\n')

    def serve(self, url: str, body: bytes) -> None:
        """Answer one URL on any host with these bytes, ahead of what this fake would say there."""
        self.plain[url] = body

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """What the host answers: 200, 302, 304, a refusal's status, or the connection failing."""
        url = str(request.url)
        self.asked.append(url)
        self.requests.append(request)
        if request.url.host in self.down:
            raise httpx2.ConnectError('no route to host', request=request)
        if request.url.host in self.intercepted:
            raise httpx2.ConnectError(UNTRUSTED, request=request)
        if self.flaky.get(url, 0):
            self.flaky[url] -= 1
            raise httpx2.ConnectError(f'the connection to {url} was reset', request=request)
        if request.url.host in self.failing:
            return refusal(502, 'Bad Gateway')
        if self.rate_limit_spent and request.url.host == API:
            return refusal(403, 'API rate limit exceeded', {'x-ratelimit-remaining': '0'})
        if url in self.gone:
            return refusal(410, 'Gone')
        if url in self.plain:
            return conditional(request, self.plain[url])
        if request.url.host == API:
            return self.api(request)
        if url.startswith(f'{ASSET_CDN}/'):
            return self.cdn(request)
        return self.browser_download(url)

    def api(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode()
        asked = re.fullmatch(r'/repos/([^/]+/[^/]+)/(releases|tags)(?:/([^/]+))?(?:/([^/]+))?(?:\?per_page=100)?', path)
        if asked is None:
            return refusal(404, 'Not Found')
        repo, kind, which, name = asked.groups()
        known = repo in self.releases or repo in self.tags
        if not known or (repo in self.private and 'authorization' not in request.headers):
            return refusal(404, 'Not Found')
        held = self.releases.get(repo, {})
        if kind == 'tags':
            return listing(request, [{'name': tag} for tag in newest_string_first([*self.tags.get(repo, []), *held])])
        if which is None:
            return listing(request, [held[tag].described for tag in newest_string_first(held)])
        if which == 'assets':
            # The asset itself to a caller that accepts bytes, and its description to any other.
            asset, _body = self.uploads[int(name)]
            return moved_to_the_cdn(asset) if request.headers['accept'] == 'application/octet-stream' else listing(request, asset)
        if which == 'tags':
            found = held.get(urllib.parse.unquote(name))
        else:
            public = [one for one in held.values() if not one.described['draft'] and not one.described['prerelease']]
            found = public[-1] if public else None
        return listing(request, found.described) if found else refusal(404, 'Not Found')

    def browser_download(self, url: str) -> httpx2.Response:
        """The URL a browser downloads an asset from, which answers nobody for a private repo."""
        public = [release for repo, held in self.releases.items() if repo not in self.private for release in held.values()]
        for asset in (asset for release in public for asset in release.described['assets']):
            if asset['browser_download_url'] == url:
                return moved_to_the_cdn(asset)
        return refusal(404, 'Not Found')

    def cdn(self, request: httpx2.Request) -> httpx2.Response:
        """S3 behind a signed URL, which refuses a second credential rather than ignoring it."""
        if 'authorization' in request.headers:
            return refusal(400, 'Only one auth mechanism allowed')
        _asset, body = self.uploads[int(request.url.path.rpartition('/')[2])]
        return conditional(request, body)


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def newest_string_first(tags: Iterable[str]) -> list[str]:
    """An order that is not newest first, so `v0.9.1` comes ahead of `v0.10.0`.

    Not GitHub's rule. GitHub's own listing of one repo has held that inversion, so a
    caller that takes the first match has to fail here.
    """
    return sorted(tags, reverse=True)


def listing(request: httpx2.Request, payload: object) -> httpx2.Response:
    return conditional(request, json.dumps(payload).encode())


def conditional(request: httpx2.Request, body: bytes) -> httpx2.Response:
    etag = f'W/"{sha256(body)}"'
    if request.headers.get('if-none-match') == etag:
        return httpx2.Response(304, headers={'ETag': etag})
    return httpx2.Response(200, headers={'ETag': etag}, content=b'' if request.method == 'HEAD' else body)


def moved_to_the_cdn(asset: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(302, headers={'Location': f'{ASSET_CDN}/{asset["id"]}'})


def refusal(status: int, message: str, headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(status, headers=headers, json={'message': message})
