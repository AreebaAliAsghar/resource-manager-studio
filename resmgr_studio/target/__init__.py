"""Connection to the QNX target over ssh/scp (spec §5)."""

from resmgr_studio.target.config import TargetConfig, TargetConfigError, load_target_config
from resmgr_studio.target.runner import (
    DeviceRun,
    DriverError,
    StartResult,
    StopResult,
    TargetInfo,
    TargetRunner,
    TestRun,
    describe_exit,
)
from resmgr_studio.target.transport import (
    CommandResult,
    SshTransport,
    TargetAuthError,
    TargetError,
    TargetTimeout,
    TargetUnreachable,
    Transport,
)

__all__ = [
    "CommandResult",
    "DeviceRun",
    "DriverError",
    "SshTransport",
    "StartResult",
    "StopResult",
    "TargetAuthError",
    "TargetConfig",
    "TargetConfigError",
    "TargetError",
    "TargetInfo",
    "TargetRunner",
    "TargetTimeout",
    "TargetUnreachable",
    "TestRun",
    "Transport",
    "describe_exit",
    "load_target_config",
]
