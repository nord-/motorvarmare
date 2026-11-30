import os
import stat

import pytest

from motorvarmare.contracts import Config, LowPower, PlugConfig
from motorvarmare.core.config_store import ConfigError, ConfigStore

CFG = Config((PlugConfig("a1b2c3d4", "pfx-a", "shelly-a", "Hangar 1"),
              PlugConfig("e5f6a7b8", "pfx-b", "shelly-b", "Hangar 2")), LowPower(25, 90))


def test_missing_file_gives_empty_config(tmp_path):
    assert ConfigStore(tmp_path / "config.json").load() == Config()


def test_missing_directory_created_on_save(tmp_path):
    path = tmp_path / "ny" / "katalog" / "config.json"
    ConfigStore(path).save(CFG)
    assert path.exists()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("content", [b"{inte json", b'{"v":1,"plugs":"fel"}', b'{"v":2}'])
def test_corrupt_file_raises_and_is_untouched(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_bytes(content)
    with pytest.raises(ConfigError):
        ConfigStore(path).load()
    assert path.read_bytes() == content


def test_save_is_atomic_and_mode_600(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.save(Config())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.read_bytes()

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.save(CFG)
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert os.listdir(tmp_path) == ["config.json"]
    store.save(CFG)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.listdir(tmp_path) == ["config.json"]


def test_round_trip(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(CFG)
    assert store.load() == CFG
