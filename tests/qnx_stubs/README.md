# QNX header stubs (host-side compile check only)

These are **minimal stand-ins** for a few QNX headers. They let the test suite
compile generated code with the host's `gcc -Wall -Wextra -Werror` to catch
template mistakes (syntax errors, warnings, typos) without the QNX SDP.

They are **not** the real QNX API and do not prove the code works on QNX.
The real check is compiling with `qcc` and running on QNX 8.0
(implementation plan, step 5 onwards).
