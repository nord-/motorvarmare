"""Storage of `config.json` (adopted plugs and the low-power threshold)."""

import contextlib
import os
import tempfile
from pathlib import Path

from motorvarmare.contracts import Config, ContractError, decode_config, encode


class ConfigError(RuntimeError):
    """The configuration file cannot be read."""


class ConfigStore:
    def __init__(self, path: Path):
        self._path = Path(path)

    def load(self) -> Config:
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return Config()
        except OSError as e:
            raise ConfigError(f"Cannot read {self._path}: {e}") from e
        try:
            return decode_config(raw)
        except ContractError as e:
            raise ConfigError(f"Invalid configuration in {self._path}: {e}") from e

    def save(self, cfg: Config) -> None:
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # mkstemp creates the file with mode 600 regardless of umask (even as root).
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{self._path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(encode(cfg))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
