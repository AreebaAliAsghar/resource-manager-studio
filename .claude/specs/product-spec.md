# Product Specification: ResMgr Studio

| | |
|---|---|
| **Source** | `docs/product-vision.md` |
| **Status** | Revision 2 (13 Dec): contract checking for hand-written drivers replaces the AI assistant. Awaiting review |
| **Target** | QNX SDP 8.0 (x86_64) on QEMU |
| **Deadline** | Submit by 15 Dec 2026, 8:00 PM PKT (hard deadline: midnight PKT) |

This document turns the product vision into a concrete build contract. Each section ends with acceptance criteria. A feature is done only when every one of its criteria is met.

### What changed in revision 2

- **The YAML spec is now an executable behavioural contract.** It can be used to *generate* a resource manager, or to *check* one that a developer wrote by hand. The same spec, the same shared header and the same test client are used in both cases.
- **New: `resmgr check`** builds a hand-written driver, runs it on QNX and checks it against the contract (§6).
- **New contract terms:** value ranges (`min`/`max`) and a `robustness` section (§2.4).
- **New: every check points back to the contract line it verifies**, and the report includes a coverage map of the contract (§4.3).
- **New: a hand-written reference driver with three deterministic planted bugs**, used to show that the checks catch real mistakes (§9).
- **Removed: the AI assistant.** The product works fully offline.

### Where ResMgr Studio sits

Two other QNX Global Hackathon projects work on resource managers. ResMgr Studio's focus is different:

| Project | Question it answers |
|---|---|
| resmgr-kit | "Can you generate a resource manager for me?" |
| resfuzz | "Can this resource manager be broken?" |
| **ResMgr Studio** | **"Does this resource manager, generated or hand-written, keep the promises in its contract?"** |

We describe results as *verified against the declared contract*, never as *proven correct*. Testing shows the behaviour on the inputs we try. It cannot show correctness for every possible execution.

---

## 1. Overview

ResMgr Studio uses a **device contract** (a YAML file) in two ways:

1. **Generate:** produce a QNX resource manager from the contract, then build it, run it on QNX 8.0 and check it.
2. **Check:** take a resource manager that someone wrote by hand, build it, run it on QNX 8.0 and check it against the same contract.

Both use the same engine, and both are available from:

- **The `resmgr` command-line tool**, for developers and for CI.
- **A web dashboard**, for editing contracts, one-click runs, side-by-side comparisons and the demo.

### End-to-end flow

```
                    ┌─► generate driver (Jinja2) ─┐
 contract.yaml ─► validate                         ├─► build ─► deploy ─► start ─► test ─► stop ─► report
                    └─► your driver.c  ───────────┘   (qcc)    (scp)     (ssh)   (client)  (ssh)  (JSON + UI)
                          + contract header
                          + generated test client (identical in both paths)
```

Every stage emits structured events, so the CLI and the dashboard show the same progress.

---

## 2. Device contract format

A contract describes a **device's observable behaviour**: its named state, how that state appears when the device file is read, how writes change it, which values are allowed, which `devctl` commands it supports, and how it must react to bad requests.

### 2.1 Example: temperature sensor

```yaml
name: thermo
description: Simulated temperature sensor with an alert threshold.
path: /dev/thermo
permissions: "0666"

state:
  - name: temperature
    type: int32
    initial: 22
    min: -40
    max: 125
  - name: threshold
    type: int32
    initial: 30
    min: -40
    max: 125

read:
  format: "{temperature}\n"

write:
  target: temperature

commands:
  - name: GET_TEMPERATURE
    kind: get
    field: temperature
  - name: SET_THRESHOLD
    kind: set
    field: threshold
  - name: GET_THRESHOLD
    kind: get
    field: threshold

robustness:
  concurrent_clients: 8
```

### 2.2 Example: door lock (uses an enum and actions)

```yaml
name: doorlock
description: Simulated door lock that can be locked, unlocked and queried.
path: /dev/doorlock
permissions: "0666"

state:
  - name: lock_state
    type: enum
    values: [locked, unlocked]
    initial: locked

read:
  format: "{lock_state}\n"

write:
  target: lock_state

commands:
  - name: LOCK
    kind: action
    field: lock_state
    value: locked
  - name: UNLOCK
    kind: action
    field: lock_state
    value: unlocked
  - name: GET_STATE
    kind: get
    field: lock_state
```

### 2.3 Field reference

| Key | Required | Rules |
|---|---|---|
| `name` | yes | Lowercase C identifier, 2–24 characters (`^[a-z][a-z0-9_]{1,23}$`). Used for file and symbol names. |
| `description` | yes | One sentence, 200 characters at most. Goes into the generated comments and README. |
| `path` | yes | Absolute path under `/dev/`, for example `/dev/thermo`. |
| `permissions` | no | Octal string, default `"0666"`. |
| `state` | yes | 1–8 fields. Names are unique C identifiers. |
| `state[].type` | yes | `int32`, `uint32`, `bool`, `enum` or `string`. |
| `state[].values` | enum only | 2–8 lowercase identifiers. |
| `state[].max_length` | string only | 1–128, default 32. |
| `state[].min`, `state[].max` | no, `int32`/`uint32` only | **New.** The allowed range, inclusive. Each must fit the type, and `min` ≤ `max`. Without them, the whole range of the type is allowed. `initial` and any action `value` must be inside the range. |
| `state[].initial` | yes | Must be valid for the type and inside the range. |
| `read.format` | yes | Text template. `{field}` inserts a state value. Must reference at least one field. Rendered output must fit in 256 bytes. |
| `write.target` | no | A state field. If omitted, the device is read-only and writes return `EROFS`. |
| `commands` | no | 0–16 commands, with unique `UPPER_SNAKE` names. |
| `commands[].kind` | yes | `get` (device → client), `set` (client → device) or `action` (sets a fixed value, with no data). |
| `commands[].field` | yes | A state field. |
| `commands[].value` | action only | A valid value for that field. |
| `robustness` | no | **New.** See §2.4. |

**How values are encoded:** `int32`/`uint32` are written and read as decimal text. `bool` uses `true`/`false` (also accepting `1`/`0` on write). `enum` uses one of its value names. `string` is passed through as-is, without the trailing newline. A write must contain exactly one value (surrounding whitespace is ignored). Anything else, including a number outside the range, is rejected with `EINVAL` and leaves the state unchanged.

### 2.4 The `robustness` section

These promises cover how the driver reacts to bad or heavy use. All of them are **on by default**. A contract can switch one off (`false`) or change a number.

| Key | Default | The driver promises that… |
|---|---|---|
| `oversized_write` | `true` | a `write()` larger than 256 bytes fails with `EINVAL`, and the state is unchanged |
| `short_payloads` | `true` | every `get` or `set` command sent with a payload one byte too small fails with `EINVAL` |
| `unknown_commands` | `3` | that many unknown command codes (one each with no data, data in and data out) fail with `ENOTTY` |
| `write_access` | `true` | `set` and `action` commands on a descriptor opened read-only fail with `EBADF` |
| `concurrent_clients` | `4` | that many client processes, each doing 50 reads and `get` commands at the same time, all receive correct answers (1–16 clients) |

After every robustness check, the test confirms the driver still answers correctly. If it has died or stopped responding, that is recorded as the failure (§4.4).

**Which layer these tests use.** Every check calls the normal POSIX client API: `open()`, `read()`, `write()` and `devctl()`, with sizes and codes chosen to be wrong. They test how the driver handles bad *requests*. They do **not** hand-craft raw QNX kernel messages (`MsgSend` with corrupted headers). That is fuzzing territory, and we make no claim to cover it.

### 2.5 Validation

Validation uses a Pydantic model and also checks the cross-references (fields that commands refer to, fields used in `read.format`, `initial` and `value` types, and ranges). Every error message names the YAML path and gives a fix, for example: `commands[1].field: "treshold" is not a state field. Did you mean "threshold"?`

**Acceptance criteria**
- The three example contracts (`thermo`, `doorlock`, `led`) validate cleanly.
- At least 15 invalid-contract test cases are each rejected with a precise, human-readable message, including the new range and robustness rules.
- The JSON Schema is exported to `schema/device-spec.schema.json`, so editors and the dashboard can use it.

---

## 3. Code generator

### 3.1 Generated project layout

For a contract named `thermo`, the output in `build/thermo/` is:

```
build/thermo/
├── src/
│   ├── thermo_resmgr.c      # the resource manager (generate mode only)
│   └── thermo_devctl.h      # the contract header: command codes and payload types
├── test/
│   └── thermo_test.c        # verification client that runs on QNX
├── Makefile                 # qcc build for x86_64; targets: all, clean
├── README.md                # what the device does and how to use it
└── spec.yaml                # copy of the input contract, for traceability
```

### 3.2 The resource manager (`<name>_resmgr.c`)

It uses the standard QNX 8.0 libraries: `dispatch_create()`, `iofunc_func_init()`, `iofunc_attr_init()` (with `S_IFCHR | permissions`), and `resmgr_attach()` on the contract's path, followed by a `dispatch_block()` / `dispatch_handler()` loop.

It overrides these handlers:

| Handler | Behaviour |
|---|---|
| `io_read` | Renders `read.format` from the current state into a buffer and honours `ocb->offset`, so `cat` ends cleanly. Returns 0 bytes at end of file. Updates access times through `iofunc_read_verify()`. |
| `io_write` | Checks permissions with `iofunc_write_verify()`. Reads the payload with `resmgr_msgget()` (bounded to 256 bytes), parses and validates it against `write.target`, including its range, then updates state. Returns `EINVAL` for bad input and `EROFS` if there is no write target. |
| `io_devctl` | Passes standard commands to `iofunc_devctl_default()` first. Then handles each contract command: `get` copies the field into the reply, `set` validates it (including its range) and stores it, `action` applies the fixed value. Short payloads return `EINVAL`. Changing state on a read-only descriptor returns `EBADF`. Unknown commands return `ENOTTY`, the error QNX documents for an unsupported `dcmd`. |

Other details:
- Startup options: `-v` for verbose logging. The process runs in the foreground; the runner manages its lifetime.
- Logging goes to stdout with a `[thermo]` prefix. It records start-up, each state change and each rejected request.
- Clean shutdown on `SIGTERM`/`SIGINT`, detaching the path.
- **Single-threaded dispatch** is the design for version 1. A simulated device has no blocking I/O, and this keeps the generated code easy to read.
- Every section opens with a short comment that explains *why*, not only *what*, so the code works as teaching material.

### 3.3 The contract header (`<name>_devctl.h`)

- One command code per contract command, built with the standard macros: `__DIOF` for `get`, `__DIOT` for `set`, `__DION` for `action`. All use the `_DCMD_MISC` class, with numbers starting at `0x01`.
- Fixed-size payload types: `int32_t`, `uint32_t`, `uint8_t` for `bool`, `uint32_t` holding the index for `enum` (with a generated `enum` and a names table), and `char[max_length + 1]` for `string`.
- **New:** range constants for each ranged field, for example `THERMO_TEMPERATURE_MIN` and `THERMO_TEMPERATURE_MAX`.
- The header is the binary interface of the contract. The generated driver, a hand-written driver and the test client all include the same file, so they agree on command codes and payload layouts. `resmgr contract` writes it out on its own for hand-written drivers (§6.1).

### 3.4 Quality requirements

- The output is the same every time for the same contract: stable ordering, and no timestamps in the code.
- It compiles with **no warnings** under `qcc -Vgcc_ntox86_64 -Wall -Wextra -O2`.
- No dynamic memory allocation after start-up. Every buffer is fixed-size and bounds-checked.
- The output is formatted consistently, by the templates themselves or with `clang-format` if it is installed.

**Acceptance criteria**
- All three examples generate, and compile with no warnings on the QNX toolchain.
- Golden-file tests (pytest) catch any unintended change to the generated output.
- A developer new to QNX can follow `thermo_resmgr.c` from top to bottom, judged by review against the comments requirement above.

---

## 4. Verification client (`<name>_test.c`)

The verification client is generated **from the contract only**. It never looks at the driver's source, so it is the same binary whether the driver was generated or written by hand. It is cross-compiled and **run on the QNX target**, and prints one JSON object per check, on its own line:

```json
{"check":"write_above_max","group":"range","contract":"state[0].max","status":"fail","expected":"EINVAL; temperature stays 125","actual":"EOK; temperature = 126","ms":0.31}
```

### 4.1 Functional checks

| Check | Group | Contract term | What it confirms |
|---|---|---|---|
| `path_exists` | basics | `path` | The path is registered and `stat()` reports a character device |
| `open_rdwr` | basics | `permissions` | The device opens with the expected access |
| `read_initial` | read | `read.format`, `state[].initial` | The first read matches `read.format` rendered with the initial values |
| `read_eof` | read | `read.format` | A second read at the end returns 0 (so `cat` behaves) |
| `write_valid_<n>` | write | `write.target` | Each sample valid value can be written and then read back correctly |
| `write_invalid` | write | `write.target` | Malformed input is rejected with `EINVAL`, and the state is unchanged |
| `write_readonly` | write | `write` | For read-only contracts only: writing fails with `EROFS` |
| `devctl_get_<CMD>` | devctl | `commands[i]` | Returns the current field value |
| `devctl_set_<CMD>` | devctl | `commands[i]` | The new value can be read back with a matching `get` (or through `read`) |
| `devctl_set_<CMD>_invalid` | devctl | `commands[i]` | A value invalid for the type (bool, enum or string) is rejected with `EINVAL` |
| `devctl_action_<CMD>` | devctl | `commands[i]` | The field changes to the configured value |

**Sample values** are chosen automatically for each type: for a number with a declared range, the minimum, one value in between, and the maximum, in that order (for example `-40`, `0` and `125`), so the field ends on its maximum and the range checks start from a known edge; for a number without a range, `0`, `-5` (`7` for `uint32`) and `1234`; for `enum`, every value; for `bool`, both values; for `string`, a short and a maximum-length value.

### 4.2 Range and robustness checks

| Check | Group | Contract term | What it confirms |
|---|---|---|---|
| `write_below_min`, `write_above_max` | range | `state[i].min` / `.max` | Writing `min − 1` or `max + 1` fails with `EINVAL`, and the state is unchanged |
| `devctl_set_<CMD>_below_min`, `…_above_max` | range | `state[i].min` / `.max` | The same through a `set` command |
| `robust_oversized_write` | robustness | `robustness.oversized_write` | A 300-byte write fails with `EINVAL`, and the state is unchanged |
| `robust_short_<CMD>` | robustness | `robustness.short_payloads` | Each `get`/`set` command with a payload one byte too small fails with `EINVAL` |
| `robust_unknown_<n>` | robustness | `robustness.unknown_commands` | Unknown command codes fail with `ENOTTY` |
| `robust_readonly_<CMD>` | robustness | `robustness.write_access` | `set`/`action` on a read-only descriptor fails with `EBADF`, and the state is unchanged |
| `robust_concurrent` | robustness | `robustness.concurrent_clients` | N processes × 50 operations at once all get correct answers. Reports the slowest answer |

Every range and robustness check ends by **re-reading the device** to confirm the state is unchanged and the driver is still answering. The order is fixed: functional checks first, then range checks, then robustness checks. So a crash caused by a robustness check cannot hide an earlier result.

### 4.3 Contract references and coverage

- Every check carries the **contract term** it verifies (`state[0].max`, `commands[1]`, `robustness.short_payloads`…). The host turns this into a **line number in the YAML file**, so a failure can point at the exact promise that was broken.
- The report includes a **coverage map**: every promise in the contract, and for each one the checks that verified it and their results. Promises that could not be observed are listed as *not verified*, with the reason. For example, a field with no `get` command that does not appear in `read.format` cannot be read back.

### 4.4 When the driver dies or stops answering

- If a call fails because the driver is gone (for example `ESRCH`, `EBADF` on a valid descriptor, or the path no longer exists), the client marks that check as **failed: the driver stopped running**. It then marks every remaining check **skipped: driver not running**, rather than reporting a cascade of misleading failures.
- The runner's stop stage then reports how the driver ended (for example *crashed with SIGSEGV*). The report puts the two together: *"`robust_short_SET_THRESHOLD`: the driver crashed with SIGSEGV while handling this request."*
- A driver that stops answering is caught by the existing watchdog (§5.2). The report names the check that was running.

The client exits with 0 when every check passes and 1 otherwise, and finishes with a summary line: `{"summary":{"passed":31,"failed":0,"skipped":0}}`.

**Acceptance criteria**
- All checks pass for all three generated examples and for the hand-written `thermo` driver on QNX 8.0 in QEMU.
- Each planted bug in §9 is caught by the check listed there, with the expected and actual values shown and the contract line named.

---

## 5. Target runner

The runner manages the connection to QNX 8.0 running in QEMU, using **ssh and scp**.

### 5.1 Configuration (`target.yaml`, created by `resmgr target init`)

```yaml
host: 127.0.0.1        # QEMU user-mode networking forwards this port to the VM's ssh
port: 2222
user: root
identity_file: ~/.ssh/qnx_vm
remote_dir: /tmp/resmgr-studio
connect_timeout_s: 5
command_timeout_s: 30
test_timeout_s: 20     # a driver that stops answering fails the run after this long
```

### 5.2 Operations

| Operation | Behaviour |
|---|---|
| `check` | Connects, runs `uname -a`, confirms the target is QNX 8.0 on x86_64, and reports the round-trip time |
| `deploy` | Creates `remote_dir` and copies the driver and test binaries across with `chmod +x` |
| `start` | Starts the driver in the background under a small shell supervisor that records how it exits. Saves its PID and waits until the path exists (polling, 5 s timeout). A driver that exits first is reported at once, with its exit status or signal |
| `test` | Runs the test client and streams its JSON lines back. A watchdog stops the run after `test_timeout_s`. It kills the client and then the driver, because on QNX a client waiting for a reply cannot die until the server answers. The report names the last check that completed |
| `stop` | Sends `SIGTERM` to the driver, waits, and confirms the path has gone. Falls back to `SIGKILL` after 3 s. If the driver had already exited, it reports how (for example, *crashed with SIGSEGV*) |
| `logs` | Returns the driver's stdout and stderr from this run |

The runner **always stops the driver**, even when an earlier stage fails, so later runs start clean. If a driver from an earlier run is still registered on the same path, it is stopped first. The runner treats generated and hand-written drivers exactly the same way.

**Acceptance criteria**
- `resmgr target check` reports success against the QEMU target from WSL.
- Ten back-to-back runs of the full pipeline leave no stray driver processes on the target.
- If the target is unreachable, the error says which setting to check, with no stack trace.

---

## 6. Checking a hand-written driver

### 6.1 Commands

```
resmgr contract <contract.yaml> [-o build/]
resmgr check    <contract.yaml> --driver <file.c | dir> [--driver <file.c> ...]
                [--cflags "<flags>"] [--args "<driver arguments>"]
                [-o build/] [-c target.yaml] [--json] [-v]
```

- **`resmgr contract`** writes what a developer needs to implement the contract by hand: the contract header (`<name>_devctl.h`) and `CONTRACT.md`, a readable list of every promise in the contract.
- **`resmgr check`** runs the stages `validate → generate (header and test client only) → build → deploy → start → test → stop → report`, with the developer's driver in place of the generated one.

### 6.2 How the driver is built

The build happens on the host with the QNX toolchain. Two forms of `--driver` are accepted:

| Form | Build command |
|---|---|
| One or more `.c` files | `qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -I<contract dir> <cflags> -o <name>_resmgr <files>`. Compiler warnings are shown, but they do not fail the check. |
| A directory with a `Makefile` | `make -C <dir> CONTRACT_DIR=<contract dir> OUT=<path>`. The Makefile must build an x86_64 QNX executable at `$(OUT)`. Use this form when the driver needs extra files, libraries or build settings. |

`<contract dir>` holds the generated `<name>_devctl.h`. The driver must `#include` it and use its command codes and payload types, which is how both sides agree on the binary interface.

A build failure is **exit code 3**, and the message shows the first compiler error.

### 6.3 How the driver must run

- It is started as `./<name>_resmgr <args>`, with `--args` (none by default), in the foreground, under the same supervisor as generated drivers.
- It must register the contract's `path` within 5 seconds.
- It should exit on `SIGTERM`. If it ignores it, the runner uses `SIGKILL` after 3 s and the report notes *"did not exit on SIGTERM"*. This is a note, not a failure, because the contract does not cover shutdown.

### 6.4 The report

A checked driver gets its own folder, `build/<name>-check/`, so it never overwrites the generated driver in `build/<name>/` (and a later `resmgr run` can never test the wrong binary by mistake). Its `report.json`, like every report, records:

- `implementation`: `generated`, or `hand-written` with each source file's path and SHA-256 and the compiler flags used.
- `contract`: the contract file's path and SHA-256.
- For every check: `group`, `contract` (the term) and `contract_line`.
- `coverage`: the coverage map from §4.3.
- The test client's SHA-256, which shows that two implementations were checked by the same binary.

Two more outputs support regression use:
- **`certificate.json`**, next to the report, records, in one small file, the contract hash, the test-client hash, the driver source hashes, the QNX version and architecture, the time, and the verdict with its pass, fail and skip counts. Re-running the same inputs must give the same verdict.
- **`--junit <file>`** writes the checks as JUnit XML, so `resmgr check` can gate a CI pipeline.

Exit codes are the same as for `resmgr run`: `0` the driver meets the contract, `1` a check failed or the driver crashed or hung, `2` invalid contract, `3` build failed, `4` target or connection error.

**Acceptance criteria**
- `resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c` passes every check on QNX.
- The same contract also passes with the generated driver (`resmgr run examples/thermo.yaml`), and both reports show the same test-client SHA-256.
- Each planted bug in §9 gives exit code 1, and the CLI output names the failed check, the contract line, and the expected and actual values.

---

## 7. Command-line tool (`resmgr`)

Built with **Typer**, with **Rich** for clear, coloured output.

| Command | Purpose |
|---|---|
| `resmgr init <name> [--template thermo\|doorlock\|led\|blank]` | Create a starter contract |
| `resmgr validate <spec>` | Validate a contract and print any errors |
| `resmgr generate <spec> [-o build/]` | Generate the C project |
| `resmgr contract <spec> [-o build/]` | Write the contract header and `CONTRACT.md` for a hand-written driver |
| `resmgr build <spec>` | Generate (if needed) and compile with `qcc` |
| `resmgr deploy <spec>` | Copy the binaries to the target |
| `resmgr test <spec>` | Start, test and stop on the target, then print the report |
| `resmgr run <spec>` | The full pipeline with the generated driver |
| `resmgr check <spec> --driver …` | The full pipeline with a hand-written driver (§6) |
| `resmgr target init \| check` | Set up and check the target connection |
| `resmgr serve [--port 8000]` | Start the dashboard |

Shared behaviour:
- `--json` makes any command print machine-readable output instead of the formatted view.
- Exit codes: `0` success, `1` a check failed or the driver crashed or hung, `2` invalid contract, `3` build failed, `4` target or connection error.
- `resmgr run` saves its report to `build/<name>/report.json`, and `resmgr check` to `build/<name>-check/report.json`, each with a `certificate.json` beside it.
- A failed check is printed with its contract line, for example: `✗ write_above_max  (thermo.yaml:13  state[0].max: 125)  expected EINVAL; temperature stays 125 · got EOK; temperature = 126`.
- The CLI checks that the QNX environment is set up (`QNX_HOST`, `QNX_TARGET`, and `qcc` on `PATH`). If it isn't, it explains how to source `qnxsdp-env.sh`.

**Acceptance criteria**
- `resmgr run examples/thermo.yaml` completes in **under 60 seconds** with QEMU already running, and every check passes.
- Each exit code can be triggered and is covered by a test.
- `resmgr --help` and the help for every subcommand are clear enough that the README does not need to repeat them.

---

## 8. Pipeline engine and events

A single `Pipeline` class runs the stages in order and publishes **events**. Both the CLI (through Rich) and the dashboard (through Server-Sent Events) display them.

```json
{"run_id":"r_7f3a","stage":"build","status":"started","ts":"..."}
{"run_id":"r_7f3a","stage":"build","status":"log","line":"qcc -Vgcc_ntox86_64 ..."}
{"run_id":"r_7f3a","stage":"test","status":"check","check":{...}}
{"run_id":"r_7f3a","stage":"report","status":"finished","result":"pass","duration_ms":38211}
```

- The stages are `validate`, `generate`, `build`, `deploy`, `start`, `test`, `stop` and `report`, for both generated and hand-written drivers.
- Only one run uses the target at a time. A second request is queued, and the queue is shown to the user.
- The 20 most recent runs are kept in memory and saved to `build/runs/`.

---

## 9. Hand-written reference driver and planted bugs

To show that the contract checks a driver ResMgr Studio did not write, the repository includes one.

### 9.1 The reference driver

`examples/handwritten/thermo/thermo_driver.c` implements the `thermo` contract **by hand, in a deliberately different style** from the generated code:

- It parses with `strtol` and explicit end-pointer checks instead of the generator's parser.
- It keeps the command handling in a lookup table instead of a `switch`.
- It reads write payloads with `resmgr_msgread()` instead of `resmgr_msgget()`.
- It includes only `thermo_devctl.h` from the contract.

With no planted bugs enabled it must pass every check, exactly like the generated driver.

### 9.2 The three planted bugs

Each bug is switched on with a compiler flag, so it is **deterministic** and the clean driver stays untouched:

```
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c --cflags "-DBUG_RANGE"
```

| Flag | The mistake | Caught by | Contract term | Expected | Actual | Kind of failure |
|---|---|---|---|---|---|---|
| `-DBUG_RANGE` | An off-by-one range check in `write()`: `value > 126` instead of `value > 125` | `write_above_max` | `state[0].max: 125` | `EINVAL`; temperature stays 125 | `EOK`; temperature = 126 | Contract violation: a value outside the range was accepted |
| `-DBUG_ERRNO` | `SET_THRESHOLD` rejects an out-of-range value with `ERANGE` instead of the promised `EINVAL` | `devctl_set_SET_THRESHOLD_below_min` and `devctl_set_SET_THRESHOLD_above_max` (the wrong code is used on both sides of the range) | `state[1].min: -40`, `state[1].max: 125` | `EINVAL`; threshold unchanged | `ERANGE`; threshold unchanged | Wrong error code: the value is rejected, but not as promised |
| `-DBUG_SHORT_CRASH` | `SET_THRESHOLD` skips the payload-size check and reads the value through a pointer that is `NULL` when the payload is short | `robust_short_SET_THRESHOLD` | `robustness.short_payloads` | `EINVAL`; driver keeps running | No reply: the driver crashed with `SIGSEGV`; the remaining checks are skipped | Process failure |

Every other check must still pass with each bug enabled, apart from the checks skipped after the crash. This shows that each check pinpoints its own bug.

**Optional fourth bug:** `-DBUG_HANG` makes `GET_THRESHOLD` block forever. The existing watchdog catches it. The first request that blocks is the read-back inside `devctl_set_SET_THRESHOLD`, so the message is *"stopped answering after 'devctl_get_GET_TEMPERATURE'"*, the last check that completed.

**Acceptance criteria**
- The clean reference driver passes every check on QNX 8.0.
- Each planted bug fails exactly as described in the table, every time, across 5 repeated runs.
- `scripts/reliability_check.py` runs the bug drills alongside the existing fault drills.

---

## 10. Web dashboard

**Frontend:** React, TypeScript and Vite, with Mantine components and Monaco for the code and YAML editors.
**Backend:** FastAPI inside the same Python package, served by `resmgr serve`. In production the built frontend is served from the same port.

### 10.1 Screens

1. **Contract editor**
   - A form view and a YAML view, kept in sync both ways and validated live. *(Done in revision 1.)*
   - Template picker: thermo, doorlock, led or blank.
   - The form gains range (`min`/`max`) inputs and a robustness section.
2. **Driver source**
   - A switch between **Generated driver** and **My driver**.
   - *My driver*: drop or paste a `.c` file, or load the reference driver. A **Fault lab** panel turns the planted bugs on and off.
   - Code preview tabs show either the generated files or the hand-written source with the contract header.
3. **Run.** A single *Run on QNX* button. A stage timeline updates live, with checks grouped as basics, read, write, devctl, range and robustness. *(Timeline done in revision 1.)*
4. **Report**
   - **Contract violation card** for each failed check: the contract line, which is also highlighted in the YAML editor, the request sent, the expected and actual results, and the driver's state or exit.
   - **Coverage map:** every promise in the contract, marked verified, failed or not verified.
   - A `report.json` download.
5. **Compare.** The last generated-driver run and the last hand-written run side by side: the same checks, the same test-client hash, and their results next to each other.
6. **Target status.** Shown in the header: a connected or disconnected indicator, the QNX version and the ping time, polled every 10 seconds. *(Done.)*

### 10.2 API

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Server health |
| `GET /api/target` | Target status (cached `check`) |
| `GET /api/templates` · `GET /api/templates/{name}` | Example contracts |
| `GET /api/drivers/reference` | The hand-written reference driver's source and its available bug flags |
| `POST /api/spec/validate` | Validate a contract and return structured errors |
| `POST /api/generate` | Return the generated files as JSON (`{path: content}`) |
| `GET /api/schema` | The contract JSON Schema |
| `POST /api/runs` | Queue a run. The body holds the contract text, and optionally `driver: {files: {name: text}, bugs: [...]}` for a hand-written driver. Returns the `run_id` and its place in the queue |
| `GET /api/runs` | Recent runs, newest first |
| `GET /api/runs/{id}/events` | Stream the run's events (SSE). Each event has a sequence number, so a reconnecting browser can resume with `Last-Event-ID`. An `end` event closes the stream |
| `GET /api/runs/{id}` | Status, plus the full report once finished |
| `GET /api/runs/{id}/report.json` | Download the report |

The server takes contracts and driver sources as text only, never as file paths. Contracts are capped at 64 KB, and driver sources at 256 KB in total. Compiler options from the browser are limited to the known bug flags, so a request cannot pass arbitrary options to `qcc`. The server writes only under its output folder, and listens on 127.0.0.1 unless told otherwise. Hand-written code is only compiled on the host. It runs only on the QNX target.

**Acceptance criteria**
- The demo flow works from the dashboard in a Windows browser: generated driver passes → reference driver passes → each planted bug is caught and shown on a violation card.
- The dashboard looks polished at 1920×1080, which is the size we record the demo video at.
- If the target is disconnected, the Run button is disabled and a clear reason is shown. *(Done.)*

---

## 11. Repository layout

```
qnx-hackathon/
├── resmgr_studio/                # Python package
│   ├── cli.py
│   ├── spec/                     # Pydantic models, loader, validator, JSON Schema export
│   ├── generator/
│   │   ├── render.py
│   │   ├── checks.py             # derives every check from the contract
│   │   └── templates/            # *.c.j2, *.h.j2, Makefile.j2, README.md.j2, CONTRACT.md.j2
│   ├── target/                   # ssh runner, target configuration
│   ├── pipeline.py               # stages and events, for generated and hand-written drivers
│   └── server/                   # FastAPI app
├── dashboard/                    # React + TypeScript + Vite
├── examples/
│   ├── thermo.yaml, doorlock.yaml, led.yaml
│   └── handwritten/thermo/       # thermo_driver.c (with the planted bugs) and README.md
├── scripts/                      # qnx-vm/ and reliability_check.py
├── schema/                       # device-spec.schema.json (generated)
├── tests/                        # pytest: spec, generator, CLI, pipeline, server (target mocked), live tests
├── docs/                         # prompts, tutorial, architecture
├── .claude/specs/                # specifications
├── pyproject.toml
├── LICENSE                       # MIT
└── README.md
```

**Where things run:** the whole tool runs **inside WSL Ubuntu 24.04**, where the QNX SDP and QEMU are installed. The dashboard is opened from a Windows browser at `http://localhost:8000` (WSL forwards localhost automatically).

---

## 12. Non-functional requirements

| Area | Requirement |
|---|---|
| Speed | Full pipeline in under 60 s with QEMU running. Code generation alone in under 1 s. |
| Reliability | Ten consecutive runs on each example with no failures and no leftover processes. Checked by `scripts/reliability_check.py`, which also runs the fault drills and the planted-bug drills |
| Driver faults | A driver that crashes, hangs or never registers is a **failure (exit 1)**, not a connection error. The message says what happened, such as *exited with status 1 before registering*, *crashed with SIGSEGV*, or *stopped answering after 'write_valid_1'* |
| Determinism | The same contract always produces the same checks in the same order, with the same sample values |
| Honest claims | Results are described as *verified against the declared contract*, never as *proven correct* |
| Works offline | Everything works with no network connection |
| Clarity | Every user-facing error names the problem and the next step to take |
| Testing | Host-side pytest suite (spec, generator, CLI, pipeline and server with a mocked target), plus live tests on QNX |
| Documentation | README (with a quick start of 5 steps or fewer), tutorial, architecture diagram, and a GIF or screenshot of the dashboard |
| Licensing | MIT. No QNX licence keys, serial numbers or SDP files in the repository |

---

## 13. Tutorial (bonus prize entry)

**Title:** *Write a QNX resource manager and check it against a contract*
**Location:** `docs/tutorial.md`, with screenshots.

1. What a resource manager is, and why QNX uses them (with a short diagram).
2. Write the `thermo` contract step by step, including ranges and robustness.
3. Generate a driver from it, and walk through the key parts of the generated C code (`resmgr_attach`, `io_read` with offsets, `io_devctl`).
4. Build it with `qcc`, run it on QNX in QEMU, and use it from the shell with `cat` and `echo`.
5. Run the automatic verification and read the report.
6. Check a hand-written driver against the same contract with `resmgr check`.
7. Turn on a planted bug, watch the check catch it, read the violation, and fix it.

**Acceptance criteria:** someone else can follow it from start to finish on a fresh setup and get every check passing.

---

## 14. Delivery plan

| When (PKT) | Milestone | Done when |
|---|---|---|
| 13 Dec | Environment, generator, verification client, runner, pipeline, CLI, reliability, API, dashboard | **Done** (implementation plan steps 1–10) |
| **13 Dec, night** | Contract terms: ranges and robustness in the spec, generator and test client; contract references | All examples pass the extended checks on QNX |
| **14 Dec, morning** | `resmgr contract` and `resmgr check`; reference driver; the three planted bugs | §6 and §9 acceptance criteria met on QNX |
| **14 Dec, afternoon–evening** | Dashboard: driver source, fault lab, violation cards, coverage, compare | Demo flow works in the browser |
| **15 Dec, by 2 PM** | README, tutorial, architecture diagram, polish. **Feature freeze at 2 PM** | Tutorial followed from scratch successfully |
| **15 Dec, 2–8 PM** | Demo video (under 3 minutes), public repo, Devpost write-up, **submit** | Devpost confirms the submission |

If the plan slips, the order of priority is:
1. The hand-written driver passing the same contract, and the three planted bugs caught on QNX, from the CLI.
2. Documentation and submission.
3. Dashboard additions: violation cards first, then fault lab, compare and coverage.

---

## 15. Open questions

### Settled

1. **QEMU networking and ssh. Settled (13 Dec).**
   - `mkqnximage --ssh-ident=<key>.pub` builds an image that starts `sshd` and lets root log in with that key.
   - The SDK's own launcher (`mkqnximage --run`) wants a network bridge, which needs `sudo`. We use `mkqnximage` only to build the image, and boot it ourselves with QEMU user-mode networking, forwarding `127.0.0.1:2222` to the VM's port 22.
   - No sudo is needed. The guest gets its address by DHCP, and the `target.yaml` defaults stand as written.
   - The steps are scripted in `scripts/qnx-vm/`. Boot to ssh takes about 15 s with KVM.
2. **Toolchain variant. Settled (13 Dec).**
   - `qcc -Vgcc_ntox86_64` (GCC 12.2.0) produces x86_64 binaries that run on the image. `uname` reports `QNX 8.0.0 x86pc x86_64`.
   - Binaries copy across with plain `scp`, so the legacy `-O` flag isn't needed. Running from `/tmp` is fine.
3. **Unknown `devctl` commands. Settled (13 Dec): the first spec was wrong.**
   - The first run on real QNX showed the error an unknown command must give.
   - The QNX 8.0 `devctl()` documentation lists `ENOTTY` ("the device doesn't support the dcmd command") and does not list `ENOSYS`.
   - The generated driver now returns `ENOTTY`, and §3 and §4 have been updated.
4. **AI assistant. Settled (13 Dec): dropped.**
   - It weakened the product's focus, and it needed an API key and network access.
   - It is listed as future work on Devpost.

### Still open

5. **Client error when a driver dies mid-request.** *Answered on 14 Dec 2026 on QNX 8.0:* the `devctl()` in flight when the driver crashes returns `ESRCH`, and later calls on the same descriptor return `EBADF`. The client does not rely on either code: it decides the driver has stopped when the device path is gone (`stat()` fails), which works for every kind of request.
6. **Hackathon rules:** confirm the exact submission requirements on the official Devpost rules page (video length, licence, eligibility of the tutorial).

---

## 16. Out of scope

- Real hardware access: registers, interrupts, DMA or `mmap` of device memory.
- Multi-threaded resource managers, multiple paths per driver, and directory or filesystem-style managers.
- Raw-message fuzzing: hand-crafted kernel messages, coverage-guided input generation and failure minimisation (see resfuzz).
- Static analysis of driver source code.
- Claims of correctness beyond the declared contract.
- AI-generated specifications or code.
- Targets other than QNX 8.0 x86_64 on QEMU (for example Raspberry Pi).
- Safety certification or production-readiness claims.
