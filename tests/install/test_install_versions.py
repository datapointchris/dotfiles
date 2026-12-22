"""The version `packages resolve` names for a Go tool, which is the one it asks the module proxy for."""

from __future__ import annotations

from fake_upstreams import FakeUpstreams

from dotfiles import catalog
from dotfiles import go_proxy
from dotfiles import install_versions


def test_a_go_tool_resolves_to_the_highest_release_its_module_lists(upstreams: FakeUpstreams) -> None:
    """The package path walks up to the module, a capital is escaped, and a pre-release is passed over.

    The proxy answers 404 for a path it never saw and 410 for one it saw and dropped.
    """
    module = f'{go_proxy.PROXY_URL}/github.com/!owner/tool'
    upstreams.gone.add(f'{module}/cmd/@v/list')
    upstreams.serve(f'{module}/@v/list', b'v1.2.0\nv1.10.0-rc.1\nv1.9.3\n')
    entry = catalog.GoTool.from_mapping({'name': 'tool', 'package': 'github.com/Owner/tool/cmd/tool'})

    assert install_versions.version_of(entry) == '1.9.3'
