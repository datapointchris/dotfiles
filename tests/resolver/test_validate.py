"""Whether the declaration itself holds together, checked against the typed loaders.

The findings are objects, and the assertions are about them rather than about a
printed report, whose wording is free to change. With no profile this is the
commit gate: every tool set base declares is resolved alone, and every config in
the tree is read.

Each test builds only the files its check needs. A section absent from `packages`
means no such entries exist in the synthetic world.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from dotfiles import bundle_service
from dotfiles import catalog
from dotfiles import paths
from dotfiles import validate
from dotfiles.validate import Severity

TASK = [{'name': 'task', 'package': 'github.com/go-task/task/v3/cmd/task'}]


def tree(root: Path, *, packages: dict[str, Any] | None = None, tool_sets: dict[str, dict[str, Any]] | None = None) -> Path:
    install = root / 'install'
    install.mkdir(parents=True, exist_ok=True)
    (install / 'packages.yml').write_text(yaml.safe_dump(packages or {}, sort_keys=False))
    for name, content in (tool_sets or {}).items():
        (install / 'tool-sets').mkdir(exist_ok=True)
        (install / 'tool-sets' / f'{name}.yml').write_text(yaml.safe_dump(content, sort_keys=False))
    return root


def messages(findings: tuple[validate.Finding, ...], severity: Severity) -> list[str]:
    return [finding.message for finding in findings if finding.severity is severity]


def test_a_consistent_tree_has_nothing_to_report(tmp_path: Path) -> None:
    root = tree(
        tmp_path,
        packages={
            'go_tools': TASK,
            'github_releases': [{'name': 'fzf', 'repo': 'junegunn/fzf'}],
            'custom_installers': [{'name': 'theme', 'description': 'Theme installer'}],
        },
        tool_sets={'desk': {'go_tools': ['task'], 'github_releases': ['fzf'], 'custom_installers': ['theme']}},
    )

    assert validate.declaration(root) == ()


# ─────────────────────────────────────────────────────────────────────────────
# What the loaders refuse reaches the report rather than becoming a traceback
# ─────────────────────────────────────────────────────────────────────────────


def test_an_entry_the_catalog_refuses_is_an_error(tmp_path: Path) -> None:
    """Every per-entry rule is the section's dataclass, tested directly in
    `test_catalog.py`. What is asserted here is that a refusal reaches this
    report — no unit test of the loader can answer that."""
    root = tree(tmp_path, packages={'github_releases': [{'name': 'fzf'}]})

    found = validate.declaration(root)

    assert [finding.severity for finding in found] == [Severity.ERROR]
    assert 'repo' in found[0].message


def test_a_catalog_that_will_not_load_stops_the_rest(tmp_path: Path) -> None:
    """Everything else is measured *against* the catalog, so findings derived from
    a file nobody could parse would describe a declaration that does not exist."""
    root = tree(tmp_path, packages={'github_releases': [{'name': 'fzf'}]}, tool_sets={'desk': {'go_tools': ['ghost']}})

    found = validate.declaration(root)

    assert all(finding.section == 'github_releases' for finding in found)


def test_a_tool_set_that_will_not_load_is_reported_and_named(tmp_path: Path) -> None:
    """A key only a profile may carry, such as which box it is, is refused in a tool set that several boxes share."""
    root = tree(tmp_path, tool_sets={'desk': {'system_packages': True}})

    found = validate.declaration(root)

    assert [finding.section for finding in found] == ['tool-set']
    assert 'system_packages' in found[0].message


# ─────────────────────────────────────────────────────────────────────────────
# The questions no single file can answer about itself
# ─────────────────────────────────────────────────────────────────────────────


def test_a_name_two_tool_sets_copy_is_an_error(tmp_path: Path) -> None:
    """Two tool sets that never compose each listing `task` is the copy a shared tool set removes."""
    root = tree(tmp_path, packages={'go_tools': TASK}, tool_sets={name: {'go_tools': ['task']} for name in ('one', 'two')})

    assert messages(validate.declaration(root), Severity.ERROR) == [
        "go_tools entry 'task' is declared by tool set 'one' and tool set 'two'; name it once, in a tool set each box takes"
    ]


@pytest.mark.parametrize(
    ('section', 'declared', 'named'),
    [
        ('go_tools', TASK, ['task', 'ghost-tool']),
        ('custom_installers', [{'name': 'theme', 'description': 'Theme installer'}], ['theme', 'ghost-tool']),
        ('npm_globals', {'linters': [{'name': 'prettier'}]}, ['prettier', 'ghost-tool']),
    ],
)
def test_a_tool_set_naming_an_entry_that_does_not_exist_is_an_error(tmp_path: Path, section: str, declared: Any, named: list[str]) -> None:
    """The check the resolver cannot make: subscription is a membership test, so
    a name matching nothing is silently dropped rather than refused."""
    root = tree(tmp_path, packages={section: declared}, tool_sets={'desk': {section: named}})

    found = validate.declaration(root)

    assert [(finding.section, finding.severity) for finding in found if 'ghost-tool' in finding.message] == [(section, Severity.ERROR)]


@pytest.mark.parametrize('section', ['cargo_packages', 'go_tools'])
def test_a_pattern_with_no_repo_to_expand_it_against_is_a_warning(tmp_path: Path, section: str) -> None:
    """Both sections carrying the pair, because the check derives them from the
    dataclasses rather than naming one.

    A warning, not an error: the tool installs by whatever its manager does
    without a prebuilt asset, so the declaration is degraded rather than broken.
    """
    entry: dict[str, Any] = {'name': 'ghost', 'binary_pattern': 'ghost-{version}.tar.gz'}
    if section == 'go_tools':
        entry['package'] = 'example.com/ghost'
    root = tree(tmp_path, packages={section: [entry]})

    found = validate.declaration(root)

    assert messages(found, Severity.WARNING) == ["'ghost' declares binary_pattern but no github_repo, so no asset URL can be built"]
    assert validate.errors(found) == ()


def test_a_repo_with_no_pattern_to_expand_is_the_same_warning(tmp_path: Path) -> None:
    """The other direction. A row keeping its repo and losing its pattern is exactly what a bundle cannot stage."""
    root = tree(tmp_path, packages={'cargo_packages': [{'name': 'ghost', 'github_repo': 'someone/ghost'}]})

    assert messages(validate.declaration(root), Severity.WARNING) == [
        "'ghost' declares github_repo but no binary_pattern, so no asset URL can be built"
    ]


def test_a_winget_row_naming_half_its_pair_is_reached_too(tmp_path: Path) -> None:
    """`winget_packages` spells its pair `repo`/`asset`. Membership comes from
    `Entry.asset_fields`, so the section is covered by declaring its pair."""
    root = tree(tmp_path, packages={'winget_packages': [{'name': 'ghost', 'winget': 'Some.Ghost', 'repo': 'someone/ghost', 'asset': ''}]})

    assert messages(validate.declaration(root), Severity.WARNING) == ["'ghost' declares repo but no asset, so no asset URL can be built"]


def test_the_real_declaration_is_sound() -> None:
    """The gate the pre-commit hook is. Every synthetic test above proves a check
    fires; this proves the repo passes all of them at once, warnings included."""
    assert validate.declaration() == ()


# ─────────────────────────────────────────────────────────────────────────────
# Invariants the loader cannot express, asked of the real files
# ─────────────────────────────────────────────────────────────────────────────


def test_a_tool_set_installing_npm_globals_also_installs_fnm() -> None:
    """The node toolchain is planned because npm globals are, and it needs fnm to
    put a node on PATH at all — which is how a WSL offline install died with
    `fnm not found`.

    Asked of every tool set in base, each resolved as the only thing a box takes,
    so one added tomorrow is covered the day it is written.
    """
    declaration = catalog.load(paths.PACKAGES_FILE)
    fnm = declaration.find('cargo_packages', 'fnm')
    assert fnm is not None, 'fnm is the node toolchain; nothing else puts a node on PATH'
    flag_data = validate.machines.flags_declared(paths.REPO_ROOT)

    for name, path in sorted(validate.machines.tool_set_files(paths.REPO_ROOT, (), []).items()):
        machine = validate.tool_set_alone(name, path, paths.REPO_ROOT, flag_data)
        npm = machine.subscription('npm_globals')
        if not any(npm.wants(entry) for entry in declaration.section('npm_globals')):
            continue
        assert machine.subscription('cargo_packages').wants(fnm), f'{name} installs npm globals but not fnm'


def test_fnm_overrides_both_target_triples() -> None:
    """fnm names its assets after the OS word — `fnm-linux.zip`, `fnm-macos.zip` —
    so the bare `{target}` triple 404s on every bundle build."""
    fnm = catalog.load(paths.PACKAGES_FILE).find('cargo_packages', 'fnm')

    assert isinstance(fnm, catalog.CargoPackage), 'fnm is the node toolchain; nothing else puts a node on PATH'
    assert (fnm.linux_target, fnm.darwin_target) == ('linux', 'macos')


# ─────────────────────────────────────────────────────────────────────────────
# The git include scheme, whose two rules git itself cannot enforce
# ─────────────────────────────────────────────────────────────────────────────


def git_tree(root: Path, *, variants: dict[str, str], includes: list[str]) -> Path:
    """A configs/ tree carrying variant gitconfigs and the common file naming them.

    `variants` maps an `<axis>/<value>` directory to the gitconfig basename it
    ships, so a test can put the wrong name in the right place.
    """
    tree(root)
    common = root / 'configs' / 'common' / '.config' / 'git'
    common.mkdir(parents=True, exist_ok=True)
    (common / 'common.gitconfig').write_text('\n'.join(f'[include]\npath = ~/.config/git/{name}' for name in includes))
    for coordinate, filename in variants.items():
        variant = root / 'configs' / coordinate / '.config' / 'git'
        variant.mkdir(parents=True, exist_ok=True)
        (variant / filename).write_text('[core]\nautocrlf = input')
    return root


def test_a_variant_gitconfig_named_for_its_value_and_included_is_silent(tmp_path: Path) -> None:
    root = git_tree(tmp_path, variants={'virtualization/wsl': 'wsl.gitconfig'}, includes=['wsl.gitconfig'])

    assert validate.declaration(root) == ()


def test_a_variant_gitconfig_named_for_its_axis_is_an_error(tmp_path: Path) -> None:
    """A variant named for its axis, deployed to `~/.config/git/`, says an axis was
    chosen and never which value."""
    coordinate, misnamed = 'virtualization/wsl', 'virtualization.gitconfig'
    root = git_tree(tmp_path, variants={coordinate: misnamed}, includes=[misnamed])

    assert messages(validate.declaration(root), Severity.ERROR) == [
        f'configs/{coordinate}/.config/git/{misnamed} is named for neither its value nor anything else: '
        f"the virtualization value here is 'wsl', so it must be wsl.gitconfig"
    ]


def test_a_variant_gitconfig_no_include_names_is_an_error(tmp_path: Path) -> None:
    """git ignores an include whose target is absent, so a file nothing includes
    deploys, is never read, and reports nothing."""
    root = git_tree(tmp_path, variants={'virtualization/wsl': 'wsl.gitconfig'}, includes=[])

    assert messages(validate.declaration(root), Severity.ERROR) == [
        'configs/virtualization/wsl/.config/git/wsl.gitconfig is deployed but no include names it, so git never reads it; '
        f'add `{validate.GIT_INCLUDE_PREFIX}wsl.gitconfig` to {validate.COMMON_GITCONFIG}'
    ]


def test_an_include_no_tree_ships_is_a_warning_unless_an_overlay_or_the_box_supplies_it(tmp_path: Path) -> None:
    """Harmless to git and misleading to a reader. A file common ships beside
    common.gitconfig is shipped too, and an overlay's file and the box's own are
    included by fixed names that base never ships."""
    includes = ['wsl.gitconfig', 'native.gitconfig', 'shared.gitconfig', 'overlay.gitconfig', 'local.gitconfig']
    root = git_tree(tmp_path, variants={'virtualization/wsl': 'wsl.gitconfig'}, includes=includes)
    (root / 'configs' / 'common' / '.config' / 'git' / 'shared.gitconfig').write_text('[core]\nautocrlf = input')

    findings = validate.declaration(root)

    assert messages(findings, Severity.ERROR) == []
    assert messages(findings, Severity.WARNING) == [f"{validate.COMMON_GITCONFIG} includes 'native.gitconfig', which no variant ships"]


# ─────────────────────────────────────────────────────────────────────────────
# Configs every copy of which in one tree has to agree on
# ─────────────────────────────────────────────────────────────────────────────


def configs_tree(root: Path, *, configs: dict[str, str]) -> Path:
    """A configs/ tree whose files are written verbatim.

    Verbatim rather than assembled from a key and a value, because half of what the
    check has to get right is what is *not* a declaration — a commented-out
    example, an empty document.
    """
    tree(root)
    for relative, text in configs.items():
        config = root / 'configs' / relative
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(text)
    return root


REGISTRY = '~/.config/repos.json'


def test_two_registries_in_one_tree_is_an_error(tmp_path: Path) -> None:
    """Every copy in a tree can reach one box, so a tool reading the odd one out
    answers about a different set of repos and says nothing about having done so."""
    root = configs_tree(
        tmp_path,
        configs={
            'common/.config/alpha/config.toml': f'repos_registry = "{REGISTRY}"\n',
            'virtualization/wsl/.config/beta/config.yml': 'repos_registry: ~/elsewhere/repos.json\n',
        },
    )

    assert messages(validate.declaration(root), Severity.ERROR) == [
        f'{root} names more than one registry — '
        'configs/common/.config/alpha/config.toml says ~/.config/repos.json; '
        'configs/virtualization/wsl/.config/beta/config.yml says ~/elsewhere/repos.json'
    ]


def test_a_commented_out_or_empty_config_is_not_a_declaration(tmp_path: Path) -> None:
    """Parsed rather than matched. Every one of these files carries a comment
    explaining the key, and an empty document or a list declares no key at all."""
    root = configs_tree(
        tmp_path,
        configs={
            'common/.config/syncer/config.toml': '# repos_registry = "~/elsewhere.json"\ndefault_policy = "standard"\n',
            'common/.config/gh-dash/config.yml': '# repos_registry: somewhere\n',
            'common/.config/aerc/accounts.yml': '',
            'common/.config/zk/tags.yaml': '- one\n- two\n',
        },
    )

    assert validate.declaration(root) == ()


def test_a_config_that_will_not_parse_is_an_error(tmp_path: Path) -> None:
    """Reported rather than raised, so one unparseable file is a finding beside the others."""
    root = configs_tree(tmp_path, configs={'common/.config/alpha/config.toml': 'repos_registry = "unterminated\n'})

    assert [message.split(' — ')[0] for message in messages(validate.declaration(root), Severity.ERROR)] == [
        'configs/common/.config/alpha/config.toml cannot be read'
    ]


DOTFILES_CONFIG = '.config/dotfiles/config.toml'
STATED = '[schedule]\nenabled = false\n\n[network]\nblocked = []\n'
"""What every dotfiles config states, so a tree that omits it reports that instead of what a test is about."""

SERVICE = STATED + '\n[bundle_service]\nurl = "https://bundles.example.internal/api/v1/bundle-requests"\n'
RETIRED = STATED + '\n[remote]\nroot = "/dotfiles"\n\n[remote.transport]\nprogram = "ifiles"\n'

NATIVE, WSL = f'virtualization/none/{DOTFILES_CONFIG}', f'virtualization/wsl/{DOTFILES_CONFIG}'
"""Two values of one axis, which no box selects together, so each copy is one box's whole answer."""


def test_one_bundle_service_in_every_copy_is_silent_whatever_each_side_asks_unprompted(tmp_path: Path) -> None:
    """Only the url has to agree. Whether an apply asks unprompted is each box's own call."""
    asking = SERVICE + f'{bundle_service.REQUEST_FLAG} = true\n'
    root = configs_tree(tmp_path, configs={NATIVE: SERVICE, WSL: asking})

    assert validate.declaration(root) == ()


def test_a_bundle_service_one_copy_declares_and_another_omits_is_an_error(tmp_path: Path) -> None:
    """The likelier half of the drift, and the half a value comparison cannot see."""
    root = configs_tree(tmp_path, configs={NATIVE: SERVICE, WSL: STATED})

    assert messages(validate.declaration(root), Severity.ERROR) == [
        f'configs/{NATIVE} declares a bundle_service table and configs/{WSL} does not, so the machines reading each ask different services'
    ]


def test_two_copies_naming_different_bundle_services_is_an_error(tmp_path: Path) -> None:
    root = configs_tree(tmp_path, configs={NATIVE: SERVICE, WSL: SERVICE.replace('bundles.example', 'other.example')})

    assert messages(validate.declaration(root), Severity.ERROR) == [f'configs/{NATIVE}, configs/{WSL} name different bundle_service urls']


def test_a_leftover_remote_table_is_a_warning_naming_its_replacement(tmp_path: Path) -> None:
    root = configs_tree(tmp_path, configs={NATIVE: RETIRED, WSL: STATED})

    assert messages(validate.declaration(root), Severity.ERROR) == []
    assert messages(validate.declaration(root), Severity.WARNING) == [
        f'configs/{NATIVE} declares a remote table: {bundle_service.RETIRED_ADVICE}'
    ]


def test_a_config_that_does_not_state_the_schedule_is_an_error_and_copies_may_disagree(tmp_path: Path) -> None:
    """Silence and `enabled = false` mean the same thing and read differently, so
    each copy has to answer. Unlike the bundle service, two copies answering differently is the point of the key."""
    root = configs_tree(tmp_path, configs={NATIVE: STATED.replace('enabled = false', 'enabled = true'), WSL: STATED})
    assert validate.declaration(root) == ()

    configs_tree(tmp_path, configs={WSL: STATED.replace('[schedule]\nenabled = false\n', '')})

    assert messages(validate.declaration(root), Severity.ERROR) == [
        f'configs/{WSL} does not state schedule.enabled, '
        'so whether this machine runs a periodic check is readable only from the compiled-in default'
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Templates: rendered on every platform that selects one, with values it is asked for
# ─────────────────────────────────────────────────────────────────────────────

TEMPLATE = 'common/.config/app/app.toml.tmpl'


def template_tree(root: Path, *, required: list[dict[str, str]], text: str = 'server = "${APP_SERVER}"\n') -> Path:
    """A template every platform selects, and the register asking for its value."""
    tree(root)
    (root / 'install' / 'flags.yml').write_text(yaml.safe_dump({'required': required}, sort_keys=False))
    source = root / 'configs' / TEMPLATE
    source.parent.mkdir(parents=True)
    source.write_text(text)
    return root


def test_a_template_filling_a_value_every_platform_is_asked_for_is_sound(tmp_path: Path) -> None:
    root = template_tree(tmp_path, required=[{'name': 'APP_SERVER'}])

    assert validate.declaration(root) == ()


def test_a_template_filling_a_value_a_platform_is_never_asked_for_is_an_error(tmp_path: Path) -> None:
    """Narrowed to WSL, so every other platform selecting the template is never
    asked. Its env check and generated `~/.env` block would carry no line for the value."""
    root = template_tree(tmp_path, required=[{'name': 'APP_SERVER', 'virtualization': 'wsl'}])

    found = messages(validate.declaration(root), Severity.ERROR)

    assert sorted(message.split(' of ')[1].split(' — ')[0] for message in found) == ['archlinux', 'linux', 'macos']


def test_a_dollar_that_is_neither_a_placeholder_nor_escaped_is_an_error(tmp_path: Path) -> None:
    root = template_tree(tmp_path, required=[{'name': 'APP_SERVER'}], text='price = "$5"\n')

    found = messages(validate.declaration(root), Severity.ERROR)

    assert len(found) == 1
    assert f'configs/{TEMPLATE}' in found[0]


def test_a_template_and_a_plain_file_landing_on_one_path_collide(tmp_path: Path) -> None:
    """A template deploys without its suffix, so it claims the same target as a plain
    file of that name in a directory the same machine selects."""
    root = template_tree(tmp_path, required=[{'name': 'APP_SERVER'}])
    plain = root / 'configs' / 'virtualization' / 'wsl' / '.config' / 'app' / 'app.toml'
    plain.parent.mkdir(parents=True)
    plain.write_text('server = "elsewhere"\n')

    found = messages(validate.declaration(root), Severity.ERROR)

    assert len(found) == 1
    assert '.config/app/app.toml' in found[0]
    assert 'common' in found[0] and 'virtualization/wsl' in found[0]


def test_a_plain_file_beside_its_own_template_collides(tmp_path: Path) -> None:
    """What converting a config with `cp` rather than `git mv` leaves behind."""
    root = template_tree(tmp_path, required=[{'name': 'APP_SERVER'}])
    (root / 'configs' / TEMPLATE.removesuffix('.tmpl')).write_text('server = "elsewhere"\n')

    found = messages(validate.declaration(root), Severity.ERROR)

    assert len(found) == 1
    assert f'configs/{TEMPLATE}' in found[0]
    assert f'configs/{TEMPLATE.removesuffix(".tmpl")}' in found[0]
