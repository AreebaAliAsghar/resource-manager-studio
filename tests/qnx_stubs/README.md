# QNX header stubs (host-side compile check only)

These are **minimal stand-ins** for a few QNX headers. They let the test suite
compile generated code with the host's `gcc -Wall -Wextra -Werror` to catch
template mistakes (syntax errors, warnings, typos) without the QNX SDP.

They are **not** the real QNX API and do not prove the code works on QNX.
The real check is compiling with `qcc` and running on QNX 8.0
(implementation plan, step 5 onwards).

The same stubs are used by the **host emulator** in `tests/qnx_emulator/`,
which runs a generated driver and its test client in one process, passing
messages between them in the way QNX would. It exercises the generated logic
end to end on the host. It is a development aid, not a substitute for QNX.
