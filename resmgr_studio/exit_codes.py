"""Process exit codes shared by every CLI command (spec §7)."""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    TESTS_FAILED = 1  # a check failed, or the driver crashed or hung
    INVALID_SPEC = 2
    BUILD_FAILED = 3
    TARGET_ERROR = 4
