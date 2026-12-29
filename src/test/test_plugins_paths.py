"""Names that become folders under ``data/agent_plugins`` (``src/plugins/paths.py``)."""

import pytest

from src.plugins import marketplace, paths
from src.plugins.errors import PluginError

BAD = ["", ".", "..", "../x", "a/b", "a\\b", "/etc", "C:/x", "kit\n", "a" * 65]


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "plugins_root", lambda: tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", BAD)
def test_bad_ids_are_refused(root, name):
    """Also a final newline, which ``re.match`` with ``$`` accepts."""
    for folder_of in (paths.installed_dir, paths.plugin_data_dir, paths.staging_dir):
        with pytest.raises(PluginError):
            folder_of(name)
    assert marketplace.cached(name) is None


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "a/b", "/etc"])
def test_child_stays_directly_inside(root, name):
    """The check on the path holds even without the one on the name."""
    with pytest.raises(PluginError):
        paths.child(root, name)


def test_good_ids_keep_their_place(root):
    """Installed plugins must be found where they were before."""
    assert paths.installed_dir("kit") == root / "installed" / "kit"
    assert paths.staging_dir("a" * 32) == root / "staging" / ("a" * 32)
