"""A TLS-intercepting proxy, reported as itself rather than as an outage.

A managed network puts a machine behind one. curl's 60 is a certificate it will not
verify, which is one CA import away from fixed and reads as a blocked network. Every
layer on that path can narrow its answer to a bool or a bare number, and then the cause
exists nowhere: not on screen, not in the run record, not in the debug stream.

These pin the places the reason survives.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
import spies
from fake_upstreams import UNTRUSTED
from fake_upstreams import FakeUpstreams

from dotfiles import diagnose
from dotfiles import downloads
from dotfiles import github_release
from dotfiles import network
from dotfiles import processes
from dotfiles.providers import script
from dotfiles.providers.custom import Reach

CURL_REJECTED_A_CERTIFICATE = """curl: (60) SSL certificate OpenSSL verify result: unable to get local issuer certificate (20)
More details here: https://curl.se/docs/sslcerts.html

curl failed to verify the legitimacy of the server and therefore could not
establish a secure connection to it. To learn more about this situation and
how to fix it, please visit the webpage mentioned above.
"""
"""Verbatim, from an `apply` run behind such a proxy.

Written out rather than shortened because the shape is the subject: five non-blank
lines, the cause on the first and three lines of closing advice at the end.
"""


def test_a_refused_certificate_leaves_the_transport_and_is_explained_as_a_proxy(tmp_path: Path, upstreams: FakeUpstreams) -> None:
    """An error that says nothing still names its type, which tells a refused connection from a 404."""
    upstreams.intercepted.add('example.test')

    answered = downloads.fetch('https://example.test/fd', tmp_path / 'fd')

    assert not answered
    assert answered.reason == f'ConnectError: {UNTRUSTED}'
    assert diagnose.INTERCEPTED_CAUSE in diagnose.explain('packages/ghrelease/fd', f'could not download fd: {answered.reason}').splitlines()
    assert github_release.Fetched.failed(httpx2.ConnectError('')).reason == 'ConnectError'


def test_the_fix_names_a_store_that_exists_and_a_machine_with_none_says_so(tmp_path: Path) -> None:
    """A reader told to drop a CA where their distribution does not look will conclude the
    certificate was not the problem. A Mac keeps its own in the Keychain, so it has none of
    the directories."""
    absent = {str(tmp_path / 'absent'): 'never'}

    found = diagnose.intercepted({**absent, str(tmp_path): 'sudo refresh-trust'})
    nowhere = diagnose.intercepted(absent)

    assert str(tmp_path) in found.fix
    assert found.fix.endswith('sudo refresh-trust')
    assert (bool(found.unavailable), nowhere.fix, len(nowhere.unavailable)) == (False, '', 1)


@pytest.mark.parametrize(
    ('program', 'code', 'said', 'refusal', 'detail'),
    [
        ('curl', 60, CURL_REJECTED_A_CERTIFICATE, network.Refusal.INTERCEPTED, diagnose.INTERCEPTED_CAUSE),
        ('curl', 7, '', network.Refusal.BLOCKED, diagnose.CURL_CAUSES[7]),
        ('curl', 211, '', network.Refusal.NONE, ''),
        ('git', 128, 'remote: hidden\nfatal: not found\n', network.Refusal.REPORTED, 'fatal: not found'),
    ],
)
def test_a_probe_says_which_kind_of_no_it_got(
    program: str, code: int, said: str, refusal: network.Refusal, detail: str, fake_bin: Path, tmp_path: Path
) -> None:
    """A blocked host wants an offline bundle and an untrusted certificate wants a CA, so an
    intercepted machine read as a blackholed one costs hours of building a bundle. A code
    that nothing names gets no cause."""
    spies.install_spy(fake_bin, tmp_path / 'argv', name=program, code=code, said=said)
    reach = Reach.CLONE if program == 'git' else Reach.DOWNLOAD

    measured = network.measure(network.Probe('github_release', 'fd', 'https://github.com/x/fd', reach))

    assert (measured.reachable, measured.refusal, measured.detail) == (False, refusal, detail)


@pytest.mark.parametrize(
    ('transcript', 'kept'),
    [
        pytest.param('  \n\n', [], id='it said nothing'),
        pytest.param('banner\n' * 40 + 'the cause\n', ['banner', 'banner', 'the cause'], id='the tail'),
        pytest.param(
            CURL_REJECTED_A_CERTIFICATE,
            [CURL_REJECTED_A_CERTIFICATE.splitlines()[0], *CURL_REJECTED_A_CERTIFICATE.splitlines()[-3:]],
            id='a cause above the tail',
        ),
        pytest.param(f'downloading\n{UNTRUSTED}\n', ['downloading', UNTRUSTED], id='a cause in the tail'),
    ],
)
def test_a_failed_vendor_script_says_what_it_said_and_never_loses_the_cause(transcript: str, kept: list[str]) -> None:
    """An installer prints its banner and progress before it fails, so the tail is what
    matters. curl prints its diagnosis first and five lines of advice after it."""
    status, *said = script.failure('uv', processes.Completed(('bash',), 60, transcript)).splitlines()

    assert '60' in status
    assert said == kept
