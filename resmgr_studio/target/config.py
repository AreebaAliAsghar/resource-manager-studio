"""Target connection settings, read from `target.yaml` (spec §5.1).

The defaults match the VM built by scripts/qnx-vm/, so a missing file is not an
error: the runner simply uses the defaults and says so.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DEFAULT_CONFIG_FILE = Path("target.yaml")
CONFIG_ENV_VAR = "RESMGR_TARGET"


class TargetConfigError(Exception):
    """The target settings file is missing, unreadable or invalid."""

    def __init__(self, message: str, source: Path | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.source = source


class TargetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field("127.0.0.1", min_length=1)
    port: int = Field(2222, ge=1, le=65535)
    user: str = Field("root", min_length=1)
    identity_file: str = "~/.ssh/qnx_vm"
    remote_dir: str = "/tmp/resmgr-studio"
    connect_timeout_s: int = Field(5, ge=1, le=120)
    command_timeout_s: int = Field(30, ge=1, le=600)
    test_timeout_s: int = Field(20, ge=1, le=600)

    # Where these settings came from: a file, or the built-in defaults (None).
    _source: Path | None = None

    @field_validator("remote_dir")
    @classmethod
    def _absolute_remote_dir(cls, value: str) -> str:
        value = value.rstrip("/")
        if not value.startswith("/") or value in ("", "/"):
            raise ValueError("must be an absolute folder on the target, such as /tmp/resmgr-studio")
        if any(ch in value for ch in " '\"\\$`;&|<>*?"):
            raise ValueError("must not contain spaces or shell special characters")
        return value

    @property
    def source(self) -> Path | None:
        return self._source

    @property
    def identity_path(self) -> Path:
        return Path(os.path.expanduser(self.identity_file))

    @property
    def address(self) -> str:
        return f"{self.user}@{self.host}:{self.port}"

    def to_yaml(self) -> str:
        return TARGET_TEMPLATE.format(**self.model_dump())


TARGET_TEMPLATE = """\
# How ResMgr Studio reaches the QNX target.
# The defaults match the VM from scripts/qnx-vm/ (QEMU user-mode networking).
host: {host}
port: {port}
user: {user}
identity_file: {identity_file}
remote_dir: {remote_dir}          # where binaries are copied on the target
connect_timeout_s: {connect_timeout_s}
command_timeout_s: {command_timeout_s}
test_timeout_s: {test_timeout_s}           # a driver that stops answering fails the run after this long
"""


def config_path(explicit: Path | None = None) -> Path:
    """The settings file to use: an explicit path, $RESMGR_TARGET, or ./target.yaml."""
    if explicit is not None:
        return explicit
    env = os.environ.get(CONFIG_ENV_VAR)
    return Path(env) if env else DEFAULT_CONFIG_FILE


def load_target_config(path: Path | None = None) -> TargetConfig:
    """Load the target settings.

    An explicitly named file must exist. When no file is named and ./target.yaml
    is absent, the built-in defaults are returned.
    """
    chosen = config_path(path)
    explicit = path is not None or CONFIG_ENV_VAR in os.environ
    if not chosen.exists():
        if explicit:
            raise TargetConfigError(f"Target settings file {chosen} does not exist. "
                                    "Create one with: resmgr target init", chosen)
        return TargetConfig()

    try:
        data = yaml.safe_load(chosen.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise TargetConfigError(f"Could not read {chosen}: {err}", chosen) from err
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise TargetConfigError(f"{chosen} should contain settings such as 'host: 127.0.0.1'.", chosen)

    try:
        config = TargetConfig(**data)
    except ValidationError as err:
        problems = []
        for e in err.errors():
            where = ".".join(str(p) for p in e["loc"]) or "(file)"
            msg = e["msg"].removeprefix("Value error, ")
            if e["type"] == "extra_forbidden":
                known = ", ".join(TargetConfig.model_fields)
                msg = f"unknown setting (known settings: {known})"
            problems.append(f"{where}: {msg}")
        raise TargetConfigError(f"{chosen} has problems:\n  " + "\n  ".join(problems), chosen) from err
    config._source = chosen
    return config
