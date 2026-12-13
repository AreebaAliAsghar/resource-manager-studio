"""Process exit codes shared by every CLI command (spec §6)."""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    TESTS_FAILED = 1
    INVALID_SPEC = 2
    BUILD_FAILED = 3
    TARGET_ERROR = 4
    AI_ERROR = 5
