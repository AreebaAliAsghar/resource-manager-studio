# Architecture

ResMgr Studio has one idea at its centre: **the contract is the test oracle.** A YAML contract says what a QNX resource manager promises. The contract produces a test client, and that client checks *any* implementation on real QNX 8.0: one generated from the same contract, or one written by hand.

This document explains how the parts fit together and why they are built this way.

## The big picture

```mermaid
flowchart TB
    subgraph Host ["Host: Linux or WSL2 Ubuntu"]
        direction TB
        Y["Contract (YAML)"] --> M["Contract model<br/>spec/ · Pydantic"]
        M --> GEN["Generator<br/>generator/ · Jinja2"]
        GEN --> HDR["name_devctl.h<br/>contract header"]
        GEN --> TST["name_test.c<br/>test client"]
        GEN --> DRV["name_resmgr.c<br/>generated driver"]
        MINE["Hand-written driver<br/>.c files or a Makefile"]
        HDR --> QCC["qcc -Vgcc_ntox86_64"]
        TST --> QCC
        DRV --> QCC
        MINE --> QCC
        PIPE["Pipeline<br/>pipeline.py"]
        RUN["Target runner<br/>target/"]
        REP["Report · coverage map<br/>certificate · JUnit"]
        CLI["CLI · Typer + Rich"]
        API["API · FastAPI + SSE"]
        WEB["Dashboard · React"]
        PIPE --> RUN
        RUN --> REP
        REP --> CLI
        REP --> API --> WEB
    end
    subgraph Target ["QNX 8.0 x86_64 in QEMU"]
        direction TB
        SUP["Supervisor script<br/>records how the driver ended"] --> D["Driver process<br/>resmgr_attach(/dev/name)"]
        T["Test client"] -- "open · read · write · devctl<br/>(QNX messages)" --> D
        WD["Watchdog"] -. "kills a hung run" .-> T
    end
    QCC -- "scp" --> Target
    RUN -- "ssh: start, test, stop" --> Target
    T -- "one JSON line per check" --> RUN
```

Every stage of `resmgr run` and `resmgr check` is a step in `pipeline.py`:

| Stage | `run` (generated driver) | `check` (your driver) |
|---|---|---|
| validate | Parse the contract and report any problem with its line number | Same |
| generate | Driver, header, test client, Makefile, README | Header and test client only |
| build | `qcc` builds the driver and the test client | `qcc` builds *your* sources against the header, and the test client |
| deploy | `scp` both binaries to `/tmp/resmgr-studio/<name>/` | Same |
| start | Start the driver under the supervisor; wait for its path to appear | Same |
| test | Run the test client; stream each check | Same |
| stop | SIGTERM, then SIGKILL; confirm the path is gone | Same |
| report | `report.json`, `certificate.json`, and with `--junit` a JUnit XML file | Same |

The CLI and the dashboard both call the same pipeline and receive the same stream of events. What you see in the terminal and in the browser always comes from one code path.

## The contract

A contract describes a *state device*. That's a driver that holds a few typed values and exposes them through the usual file operations.

```yaml
name: thermo
path: /dev/thermo
permissions: "0666"

state:
  - name: temperature
    type: int32            # int32, uint32, bool, enum or string
    initial: 22
    min: -40               # optional range for numbers
    max: 125

read:
  format: "{temperature}\n"   # what `cat` prints

write:
  target: temperature          # what `echo 30 >` changes

commands:                      # devctl() commands
  - { name: GET_TEMPERATURE, kind: get, field: temperature }
  - { name: SET_THRESHOLD,   kind: set, field: threshold }
  # kind: action sets a field to a fixed value, e.g. LOCK -> lock_state = locked

robustness:                    # promises about bad requests (all on by default)
  oversized_write: true        # a write over 256 bytes fails with EINVAL
  short_payloads: true         # a devctl with too few bytes fails with EINVAL, state unchanged
  unknown_commands: 3          # unknown devctl codes fail with ENOTTY
  write_access: true           # a set on a read-only descriptor fails with EBADF
  concurrent_clients: 8        # 8 clients reading at once all get correct answers (default 4)
```

The full format is defined by the JSON Schema in [`schema/device-spec.schema.json`](../schema/device-spec.schema.json), which editors with YAML schema support can use for autocompletion.

### From promises to checks

The generator derives checks from the contract in a fixed order, with fixed sample values. The same contract always produces the same checks.

| Contract term | Checks it produces | What a check expects |
|---|---|---|
| `path`, `permissions` | `path_exists`, `open_rdwr` | The path exists and opens for reading and writing |
| `read.format`, `initial` | `read_initial`, `read_eof` | `cat` prints the initial values; a second read returns 0 bytes |
| `write.target` | `write_valid_1..3`, `write_invalid` | Valid values are stored; text that isn't a value fails with `EINVAL` and changes nothing. A device with no `write` gets `write_readonly`, which expects `EROFS` |
| `commands` (get, set, action) | `devctl_get_X`, `devctl_set_X`, `devctl_action_X` | The reply and the state afterwards match the contract |
| `min`, `max` | `write_below_min`, `write_above_max`, `devctl_set_X_below_min`, `devctl_set_X_above_max` | One step outside the range fails with `EINVAL`, and the state is unchanged |
| `robustness.oversized_write` | `robust_oversized_write` | `EINVAL`, state unchanged |
| `robustness.short_payloads` | `robust_short_X` for each command with a payload | `EINVAL`, state unchanged |
| `robustness.unknown_commands` | `robust_unknown_1..N` | `ENOTTY`, state unchanged |
| `robustness.write_access` | `robust_readonly_X` for each `set` or `action` | `EBADF` on a read-only descriptor |
| `robustness.concurrent_clients` | `robust_concurrent` | Several client processes read the device and run a `get` command at the same time, and every answer is correct |

Each check carries the **contract term** it verifies, for example `state[0].max`. `contract.py` maps that term back to its **YAML line** using the YAML parser's node positions. That's how a violation can say *"contract line 16: `max: 125`"*.

The **coverage map** lists every promise the contract makes, with one of these statuses:
- *verified*: every check for it passed
- *broken*: a check for it failed
- *not reached*: the driver stopped first
- *not verifiable*: the run ended before any check for it ran
- *off*: switched off in the contract

## The contract header

`<name>_devctl.h` is the only thing a hand-written driver needs from ResMgr Studio. It defines:
- the device path
- the range limits, for example `THERMO_TEMPERATURE_MAX`
- the `devctl` command codes

```c
#define THERMO_DCMD_GET_TEMPERATURE __DIOF(_DCMD_MISC, 0x01, int32_t)  /* device -> client */
#define THERMO_DCMD_SET_THRESHOLD   __DIOT(_DCMD_MISC, 0x02, int32_t)  /* client -> device */
```

The test client includes the same header, so both sides agree on command codes and payload sizes by construction. `resmgr contract` writes this header together with `CONTRACT.md`, a plain-language list of every promise, so someone can implement the contract without reading any ResMgr Studio code.

## The generated driver

`resmgr_studio/generator/templates/resmgr.c.j2` produces a single-threaded resource manager that uses only the standard QNX libraries:

- **`iofunc_func_init()`** fills in the default POSIX handlers (open, close, stat, lseek, permissions). Only `read`, `write` and `devctl` are overridden.
- **`io_read`** renders the state as text and serves it from the client's file offset. It returns 0 bytes at the end, which is what lets `cat` finish.
- **`io_write`** checks the message length against what really arrived, copies the data with `resmgr_msgread()`, and stores the value only if it parses and is in range.
- **`io_devctl`** lets `iofunc_devctl_default()` handle the standard commands first. It then switches on the contract's command codes, checks the payload size and the descriptor's open mode, and returns `ENOTTY` for anything unknown.
- **`resmgr_attach()`** registers the path, and a `dispatch_block()` / `dispatch_handler()` loop serves requests until SIGTERM.

The code is heavily commented because it's meant to be read and learned from. The [tutorial](tutorial.md) walks through it.

## The test client

`test.c.j2` produces a C program that runs **on QNX**, beside the driver. Each check:

1. resets or reads the state it depends on,
2. sends real requests: `open()`, `read()`, `write()`, `devctl()`,
3. compares the `errno` and the state afterwards with the contract, and
4. prints one JSON line:

```json
{"check":"write_above_max","group":"range","contract":"state[0].max","status":"fail",
 "expected":"EINVAL; 125","actual":"EOK; 126",
 "detail":"returned EOK instead of EINVAL; state after the command does not match","ms":0.081}
```

The host reads these lines over ssh as they arrive (`verify.py`), so the CLI and the dashboard show each check live.

The client has a few defences of its own:
- If the driver dies part-way through, the client sees the device path disappear (`stat()` fails). It marks the remaining checks as skipped with the reason, instead of piling up confusing errors.
- On QNX 8.0 the `devctl()` that is in flight when a driver crashes returns `ESRCH`, and later calls return `EBADF`. The client records them but doesn't rely on them.
- The concurrency check forks several client processes. Each one reads the device and runs a `get` command over and over while the others do the same, and every answer must match the contract.

## The target runner

`target/runner.py` talks to QNX through `ssh` and `scp` (`target/transport.py`). Each stage is a single short `sh` script, so a whole run costs only a handful of round trips. The scripts use only standard `sh`, `kill`, `sleep` and `slay`, which QNX 8.0 provides.

- **Start.** The runner first stops any driver left over from an earlier run. It then starts the new driver under a small **supervisor** that writes `<pid> <exit status>` when the driver ends, and waits until the path exists. A driver that exits before registering is reported as *"exited with status 1 before registering"* or *"crashed with SIGSEGV before registering"*, with its log.
- **Test.** The test client runs under a **watchdog**. If the test client hasn't finished within the limit (`test_timeout_s`, 20 s by default), the watchdog kills the client and then the driver. The run ends with *"stopped answering after '<last check>'"* instead of hanging. Killing only the client isn't enough on QNX: a client blocked in `MsgSend()` to a hung server can't die until the server replies.
- **Stop.** SIGTERM, a grace period, then SIGKILL. The runner confirms the path is gone. If the supervisor shows that the driver had already ended, the exit status becomes the diagnosis, for example *"crashed with SIGSEGV (memory fault)"*.

Faults in the driver itself (crash, hang, never registering) are **check failures (exit 1)**, not connection errors. The target must be left clean after every run, and `scripts/reliability_check.py` checks that with repeated runs and deliberate fault drills.

## Reports and the certificate

Each run writes `report.json` with:
- the checks
- the coverage map
- the driver log
- the timings
- the target's `uname`

`certificate.json` ties a verdict to exactly what was tested:

| Field | Contents |
|---|---|
| `contract` | path and SHA-256 of the contract |
| `implementation` | generated or hand-written; each source file with its SHA-256; compiler flags |
| `test_client` | SHA-256 of the test client's source and binary |
| `target` | `QNX 8.0.0 x86_64` |
| `verdict`, `checks`, `coverage` | the result |

Two certificates with the same `test_client.binary_sha256` were produced by the same checks. The dashboard's Compare tab shows this as *"Same test client binary"*. `--junit` writes the checks as JUnit XML, grouped by contract area, so a contract can gate a CI pipeline.

## The dashboard

`resmgr serve` starts a FastAPI server that hosts the built React app and a small API:

| Endpoint | Purpose |
|---|---|
| `GET /api/target` | Connection status, polled every 10 s |
| `POST /api/spec/validate`, `POST /api/generate` | Live validation and code preview while you type |
| `POST /api/runs` | Start a run; the body is the contract text and, for a hand-written driver, its source files and the bugs to turn on |
| `GET /api/runs/{id}/events` | Server-Sent Events: each stage and each check as it happens |
| `GET /api/drivers/reference` | The reference driver and its planted bugs, for the fault lab |

For safety, the server accepts **text only, never file paths**:
- a contract is limited to 64 KB
- driver sources are limited to 256 KB and 16 files
- compiler flags from the browser are limited to the known planted-bug flags

Hand-written code is compiled on the host and runs only on the QNX target.

The frontend is React 19, TypeScript, Vite, Mantine and the Monaco editor. Everything is bundled, so it works offline. Form edits are applied to the YAML document itself (`specDoc.ts`), so comments in the contract survive switching between the form and YAML views.

## Design choices

| Choice | Why |
|---|---|
| The contract, not the code, is the oracle | A crash detector can't see a driver that answers quickly with the wrong value. A declared contract can, and it applies to any implementation |
| The test client runs on QNX, not on the host | Every check is a real QNX message to the driver, timed and observed where the driver runs |
| One test client binary for every implementation | Results for a generated and a hand-written driver are directly comparable, and the certificate proves it with a hash |
| Templates, not AI, write the C code | The output is deterministic and reviewable. The same contract always gives the same driver and the same checks |
| QEMU with user-mode networking | No bridge and no `sudo`; boots in about 15 s with KVM |
| Plain `sh` on the target | Nothing to install on QNX beyond the image's defaults |

## Source map

| Path | Role |
|---|---|
| `resmgr_studio/spec/` | Contract model, validation with line numbers, JSON Schema, starter contracts |
| `resmgr_studio/generator/` | Template context, check derivation (`checks.py`), rendering |
| `resmgr_studio/contract.py` | Contract terms → YAML lines, promises and the coverage map |
| `resmgr_studio/handwritten.py` | Building hand-written drivers, the reference driver and its planted bugs |
| `resmgr_studio/target/` | `target.yaml`, ssh/scp transport, the runner (supervisor, watchdog, stop) |
| `resmgr_studio/verify.py` | Parsing the test client's JSON lines into a report |
| `resmgr_studio/pipeline.py` | The stages, events, report, certificate and JUnit output |
| `resmgr_studio/cli.py` | The `resmgr` command |
| `resmgr_studio/server/` | FastAPI app and the run manager |
| `dashboard/src/` | The React dashboard |
| `examples/handwritten/thermo/` | An independently written driver for `thermo.yaml`, with four planted bugs |
