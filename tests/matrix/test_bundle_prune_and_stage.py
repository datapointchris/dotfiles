"""Staging a bundle and pruning the local cache, driven through the CLI.

What a box keeps once a bundle has arrived: which archives and staged bundles a
sweep removes, which full bundle it pins beneath the sparse ones, and how a
mistyped path to stage is reported.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from dotfiles.commands import staging
from dotfiles.providers import bundle
from dotfiles.vocabulary import ExitCode
from matrix.harness import Invocation
from matrix.harness import Sandbox

NEWEST = 'dotfiles-offline-v20260909T120000Z-box-linux-x86_64'
OLDER = 'dotfiles-offline-v20260101T010000Z-box-linux-x86_64'


class TestStaging:
    def test_a_named_path_that_is_not_there_is_a_usage_error(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """A typo is the caller's mistake, which is USAGE. It reached `stage` and
        came back ISSUE, so a mistyped path read to a caller as a machine fault."""
        ran = cli('bundle', 'stage', '/nope/not-here.tar.gz', catch_exceptions=True)

        assert ran.exit_code == ExitCode.USAGE
        assert 'not-here.tar.gz' in ran.stderr


class TestPruning:
    def test_local_archives_and_staged_bundles_are_swept_to_the_same_depth(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        cache = sandbox.cache / 'dotfiles' / 'bundles'
        cache.mkdir(parents=True)
        for name in (OLDER, NEWEST):
            (cache / f'{name}.tar.gz').write_text('an archive')
            (sandbox.staging / name).mkdir(parents=True)
            (sandbox.staging / name / bundle.MANIFEST).write_text('binary|fd|10.2.0|fd\n')

        ran = cli('bundle', 'prune', '--keep', '1', '--yes')

        assert ran.exit_code == ExitCode.CONVERGED
        assert (cache / f'{NEWEST}.tar.gz').is_file()
        assert not (cache / f'{OLDER}.tar.gz').exists()
        assert (sandbox.staging / NEWEST).is_dir()
        assert not (sandbox.staging / OLDER).exists()

    def test_a_limit_below_one_is_refused_rather_than_clamped(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """A flag the run cannot honor says so. Clamped in silence, `--keep 0`
        swept to one bundle while the caller believed it had asked for none."""
        (sandbox.staging / NEWEST).mkdir(parents=True)
        (sandbox.staging / NEWEST / bundle.MANIFEST).write_text('binary|fd|10.2.0|fd\n')

        ran = cli('bundle', 'prune', '--keep', '0', '--yes')

        assert ran.exit_code == ExitCode.USAGE
        assert 'the floor is 1' in ran.stderr
        assert (sandbox.staging / NEWEST).is_dir()

    def test_the_summary_reports_the_limit_that_was_applied(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """Through the machine door rather than out of the sentence. The number
        only existed inside rendered prose, so the test that checked it was
        parsing the report rather than reading the value."""
        (sandbox.staging / NEWEST).mkdir(parents=True)
        (sandbox.staging / NEWEST / bundle.MANIFEST).write_text('binary|fd|10.2.0|fd\n')

        ran = cli('bundle', 'prune', '--keep', '1', '--yes', '--json')

        assert ran.exit_code == ExitCode.CONVERGED
        assert ran.document['kept'] == 1
        assert ran.document['removed'] == []

    def test_the_newest_survives_a_limit_of_zero(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """A machine with nothing staged cannot converge offline at all, so a limit
        that emptied the staging directory would take away its only way to install
        anything."""
        (sandbox.staging / NEWEST).mkdir(parents=True)
        (sandbox.staging / NEWEST / bundle.MANIFEST).write_text('binary|fd|10.2.0|fd\n')

        cli('bundle', 'prune', '--keep', '0', '--yes')

        assert (sandbox.staging / NEWEST).is_dir()

    def test_another_machine_s_bundles_do_not_age_out_this_one_s(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """Retention counts per machine. A peer's archive can sit in this cache,
        so counting them together lets a peer's bundles take the only bundle on a
        box that cannot fetch one again."""
        cache = sandbox.cache / 'dotfiles' / 'bundles'
        cache.mkdir(parents=True)
        peers = [f'dotfiles-offline-v2026090{n}T120000Z-other-linux-x86_64' for n in range(1, 5)]
        for name in [OLDER, *peers]:
            (cache / f'{name}.tar.gz').write_text('an archive')

        ran = cli('bundle', 'prune', '--keep', '1', '--yes')

        assert ran.exit_code == ExitCode.CONVERGED
        assert (cache / f'{OLDER}.tar.gz').is_file(), 'this machine had one bundle and it was swept for a peer'
        assert (cache / f'{peers[-1]}.tar.gz').is_file(), "the peer's newest is kept too"
        assert not (cache / f'{peers[0]}.tar.gz').exists()

    def test_a_local_sweep_without_a_terminal_refuses_rather_than_deleting(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """What is here is what a firewalled box cannot download again, so a
        sweep nobody confirmed removes nothing."""
        cache = sandbox.cache / 'dotfiles' / 'bundles'
        cache.mkdir(parents=True)
        for name in (OLDER, NEWEST):
            (cache / f'{name}.tar.gz').write_text('an archive')

        ran = cli('bundle', 'prune', '--keep', '1', '--no-input')

        assert ran.exit_code == ExitCode.USAGE
        assert (cache / f'{OLDER}.tar.gz').is_file()


class TestReportingHowOldABundleIs:
    """`age_of` is what `bundle prune` prints beside each bundle it would remove."""

    def test_a_future_stamp_reads_as_no_time_at_all(self) -> None:
        """`timedelta` normalizes a negative by borrowing, so five minutes ahead is
        `days=-1, seconds=86100`, which reads as 23 hours ago unless it is clamped.
        The builder stamps the name and the offline box renders it, so skew between
        two clocks is ordinary."""
        assert staging.elapsed(dt.timedelta(minutes=-5)) == '0 minute(s)'

    def test_an_ordinary_age_is_unchanged(self) -> None:
        assert staging.elapsed(dt.timedelta(days=3)) == '3 day(s)'
        assert staging.elapsed(dt.timedelta(hours=5)) == '5 hour(s)'


SPARSE_NEWEST = 'dotfiles-offline-v20260909T120000Z-box-linux-x86_64-sparse'


class TestPinningTheFullBase:
    """A sparse bundle falls through to the full one beneath it, and retention
    could not see that: a name sorts as its stamp does, so the base is always the
    oldest and always the first thing a sweep takes."""

    def staged(self, sandbox: Sandbox, *names: str) -> None:
        for name in names:
            (sandbox.staging / name).mkdir(parents=True)
            (sandbox.staging / name / bundle.MANIFEST).write_text('binary|fd|10.2.0|fd\n')

    def test_the_newest_full_bundle_survives_a_limit_that_would_take_it(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """Every tool the sparse bundle deliberately omitted has no other source,
        on the box that cannot fetch one."""
        self.staged(sandbox, OLDER, SPARSE_NEWEST)

        ran = cli('bundle', 'prune', '--keep', '1', '--yes')

        assert ran.exit_code == ExitCode.CONVERGED
        assert (sandbox.staging / OLDER).is_dir()
        assert (sandbox.staging / SPARSE_NEWEST).is_dir()

    def test_the_pin_is_named_rather_than_silent(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """`prune --keep 1` on a stack of two keeping two reads as a broken limit
        without a word about why."""
        self.staged(sandbox, OLDER, SPARSE_NEWEST)

        ran = cli('bundle', 'prune', '--keep', '1', '--yes')
        machine_readable = cli('bundle', 'prune', '--keep', '1', '--yes', '--json')

        assert 'pinned' in ran.stdout + ran.stderr
        assert machine_readable.document['pinned'] == [OLDER]

    def test_a_newer_full_bundle_unpins_the_older_one(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """What bounds the stack. The pin moves rather than accumulating, so a
        machine holds one base and the limit's worth of everything else."""
        self.staged(sandbox, OLDER, NEWEST)

        cli('bundle', 'prune', '--keep', '1', '--yes')

        assert (sandbox.staging / NEWEST).is_dir()
        assert not (sandbox.staging / OLDER).exists()

    def test_a_stack_of_only_sparse_bundles_sweeps_as_before(self, sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
        """Nothing is pinned where there is no base. A stack with none is already
        broken and holding a member back cannot repair it."""
        older_sparse = f'{OLDER}-sparse'
        self.staged(sandbox, older_sparse, SPARSE_NEWEST)

        cli('bundle', 'prune', '--keep', '1', '--yes')

        assert (sandbox.staging / SPARSE_NEWEST).is_dir()
        assert not (sandbox.staging / older_sparse).exists()
