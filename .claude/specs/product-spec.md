# Product Specification: ResMgr Studio

| | |
|---|---|
| **Source** | `docs/product-vision.md` |
| **Status** | Draft, awaiting review |
| **Target** | QNX SDP 8.0 (x86_64) on QEMU |
| **Deadline** | Submit by 15 Dec 2026, 8:00 PM PKT (hard deadline: midnight PKT) |

This document turns the product vision into a concrete build contract. Each section ends with acceptance criteria. A feature is done only when every one of its criteria is met.

---

## 1. Overview

ResMgr Studio takes a **device specification** (a YAML file) and produces a **QNX resource manager** that has been compiled, started on QNX 8.0, and tested automatically. It can be used in two ways that share one engine:

- **The `resmgr` command-line tool**, for developers and for CI.
- **A web dashboard**, for visual editing, one-click runs and the demo.

An optional **AI assistant** turns a plain-English description into a draft specification. It never writes C code.

### End-to-end flow

```
 plain English ──(AI, optional)──► spec.yaml
                                      │
                                      ▼
   validate ─► generate ─► build ─► deploy ─► start ─► test ─► stop ─► report
   (schema)    (Jinja2)    (qcc)    (scp)     (ssh)    (client) (ssh)   (JSON + UI)
```

Every stage emits structured events, so the CLI and the dashboard show the same progress.

---

## 2. Device specification format

A specification describes a **simulated device**: some named state, how that state appears when the device file is read, how writes change it, and which `devctl` commands it supports.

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
  - name: threshold
    type: int32
    initial: 30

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
| `state[].initial` | yes | Must be valid for the type. |
| `read.format` | yes | Text template. `{field}` inserts a state value. Must reference at least one field. Rendered output must fit in 256 bytes. |
| `write.target` | no | A state field. If omitted, the device is read-only and writes return `EROFS`. |
| `commands` | no | 0–16 commands, with unique `UPPER_SNAKE` names. |
| `commands[].kind` | yes | `get` (device → client), `set` (client → device) or `action` (sets a fixed value, with no data). |
| `commands[].field` | yes | A state field. |
| `commands[].value` | action only | A valid value for that field. |

**How values are encoded:** `int32`/`uint32` are written and read as decimal text. `bool` uses `true`/`false` (also accepting `1`/`0` on write). `enum` uses one of its value names. `string` is passed through as-is, without the trailing newline. A write must contain exactly one value (surrounding whitespace is ignored). Anything else is rejected with `EINVAL`.

### 2.4 Validation

Validation uses a Pydantic model and also checks the cross-references (fields that commands refer to, fields used in `read.format`, `initial` and `value` types). Every error message names the YAML path and gives a fix, for example: `commands[1].field: "treshold" is not a state field. Did you mean "threshold"?`

**Acceptance criteria**
- The three example specifications (`thermo`, `doorlock`, `led`) validate cleanly.
- At least 15 invalid-spec test cases are each rejected with a precise, human-readable message.
- The JSON Schema is exported to `schema/device-spec.schema.json`, so editors and the dashboard can use it.

---

## 3. Code generator

### 3.1 Generated project layout

For a spec named `thermo`, the output in `build/thermo/` is:

```
build/thermo/
├── src/
│   ├── thermo_resmgr.c      # the resource manager
│   └── thermo_devctl.h      # devctl command codes and payload types (shared)
├── test/
│   └── thermo_test.c        # verification client that runs on QNX
├── Makefile                 # qcc build for x86_64; targets: all, clean
├── README.md                # what the device does and how to use it
└── spec.yaml                # copy of the input spec, for traceability
```

### 3.2 The resource manager (`<name>_resmgr.c`)

It uses the standard QNX 8.0 libraries: `dispatch_create()`, `iofunc_func_init()`, `iofunc_attr_init()` (with `S_IFCHR | permissions`), and `resmgr_attach()` on the spec's path, followed by a `dispatch_block()` / `dispatch_handler()` loop.

It overrides these handlers:

| Handler | Behaviour |
|---|---|
| `io_read` | Renders `read.format` from the current state into a buffer and honours `ocb->offset`, so `cat` ends cleanly. Returns 0 bytes at end of file. Updates access times through `iofunc_read_verify()`. |
| `io_write` | Checks permissions with `iofunc_write_verify()`. Reads the payload with `resmgr_msgget()` (bounded to 256 bytes), parses and validates it against `write.target`, then updates state. Returns `EINVAL` for bad input and `EROFS` if there is no write target. |
| `io_devctl` | Passes standard commands to `iofunc_devctl_default()` first. Then handles each spec command: `get` copies the field into the reply, `set` validates and stores it, `action` applies the fixed value. Unknown commands return `ENOTTY`, the error QNX documents for an unsupported `dcmd`. |

Other details:
- Startup options: `-v` for verbose logging. The process runs in the foreground; the runner manages its lifetime.
- Logging goes to stdout with a `[thermo]` prefix. It records start-up, each state change and each rejected request.
- Clean shutdown on `SIGTERM`/`SIGINT`, detaching the path.
- **Single-threaded dispatch** is the design for version 1. A simulated device has no blocking I/O, and this keeps the generated code easy to read.
- Every section opens with a short comment that explains *why*, not only *what*, so the code works as teaching material.

### 3.3 `devctl` header (`<name>_devctl.h`)

- One command code per spec command, built with the standard macros: `__DIOF` for `get`, `__DIOT` for `set`, `__DION` for `action`. All use the `_DCMD_MISC` class, with numbers starting at `0x01`.
- Fixed-size payload types: `int32_t`, `uint32_t`, `uint8_t` for `bool`, `uint32_t` holding the index for `enum` (with a generated `enum` and a names table), and `char[max_length + 1]` for `string`.
- The header is shared by the driver and the test client, so they always agree.

### 3.4 Quality requirements

- The output is the same every time for the same spec: stable ordering, and no timestamps in the code.
- It compiles with **no warnings** under `qcc -Vgcc_ntox86_64 -Wall -Wextra -O2`.
- No dynamic memory allocation after start-up. Every buffer is fixed-size and bounds-checked.
- The output is formatted consistently, by the templates themselves or with `clang-format` if it is installed.

**Acceptance criteria**
- All three examples generate, and compile with no warnings on the QNX toolchain.
- Golden-file tests (pytest) catch any unintended change to the generated output.
- A developer new to QNX can follow `thermo_resmgr.c` from top to bottom, judged by review against the comments requirement above.

---

## 4. Verification client (`<name>_test.c`)

The verification client is generated from the spec, cross-compiled, and **run on the QNX target**. It prints one JSON object per check, on its own line, so the host can parse the results reliably:

```json
{"check":"read_initial","status":"pass","expected":"22\n","actual":"22\n","ms":0.21}
```

### 4.1 Checks generated for every spec

| Check | What it proves |
|---|---|
| `path_exists` | The path is registered and `stat()` reports a character device |
| `open_rdwr` | The device opens with the expected access |
| `read_initial` | The first read matches `read.format` rendered with the initial values |
| `read_eof` | A second read at the end returns 0 (so `cat` behaves) |
| `write_valid_<n>` | Each sample valid value can be written and then read back correctly |
| `write_invalid` | Malformed input is rejected with `EINVAL`, and the state is unchanged |
| `write_readonly` | For read-only specs only: writing fails with `EROFS` |
| `devctl_get_<CMD>` | Returns the current field value |
| `devctl_set_<CMD>` | The new value can be read back with a matching `get` (or through `read`) |
| `devctl_action_<CMD>` | The field changes to the configured value |
| `devctl_unknown` | An unknown command returns `ENOTTY` |

**Sample values** are chosen automatically for each type: for `int32`, `0`, `-5` and `1234`; for `enum`, every value; for `bool`, both values; for `string`, a short and a maximum-length value.

The client exits with 0 when every check passes and 1 otherwise, and finishes with a summary line: `{"summary":{"passed":12,"failed":0}}`.

**Acceptance criteria**
- All checks pass for all three examples on QNX 8.0 in QEMU.
- If the driver is deliberately broken (for example the write handler's parsing), the matching check fails and its message makes the cause clear.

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

The runner **always stops the driver**, even when an earlier stage fails, so later runs start clean. If a driver from an earlier run is still registered on the same path, it is stopped first.

**Acceptance criteria**
- `resmgr target check` reports success against the QEMU target from WSL.
- Ten back-to-back runs of the full pipeline leave no stray driver processes on the target.
- If the target is unreachable, the error says which setting to check, with no stack trace.

---

## 6. Command-line tool (`resmgr`)

Built with **Typer**, with **Rich** for clear, coloured output.

| Command | Purpose |
|---|---|
| `resmgr init <name> [--template thermo\|doorlock\|led\|blank]` | Create a starter spec |
| `resmgr validate <spec>` | Validate a spec and print any errors |
| `resmgr generate <spec> [-o build/]` | Generate the C project |
| `resmgr build <spec>` | Generate (if needed) and compile with `qcc` |
| `resmgr deploy <spec>` | Copy the binaries to the target |
| `resmgr test <spec>` | Start, test and stop on the target, then print the report |
| `resmgr run <spec>` | The full pipeline, from validate through to report |
| `resmgr draft "<description>" [-o spec.yaml]` | AI: turn plain English into a draft spec |
| `resmgr target init \| check` | Set up and check the target connection |
| `resmgr serve [--port 8000]` | Start the dashboard |

Shared behaviour:
- `--json` makes any command print machine-readable output instead of the formatted view.
- Exit codes: `0` success, `1` tests failed, `2` invalid spec, `3` build failed, `4` target or connection error, `5` AI error.
- `resmgr run` saves a report to `build/<name>/report.json` (stages, timings, checks and driver logs).
- The CLI checks that the QNX environment is set up (`QNX_HOST`, `QNX_TARGET`, and `qcc` on `PATH`). If it isn't, it explains how to source `qnxsdp-env.sh`.

**Acceptance criteria**
- `resmgr run examples/thermo.yaml` completes in **under 60 seconds** with QEMU already running, and every check passes.
- Each exit code can be triggered and is covered by a test.
- `resmgr --help` and the help for every subcommand are clear enough that the README does not need to repeat them.

---

## 7. Pipeline engine and events

A single `Pipeline` class runs the stages in order and publishes **events**. Both the CLI (through Rich) and the dashboard (through Server-Sent Events) display them.

```json
{"run_id":"r_7f3a","stage":"build","status":"started","ts":"..."}
{"run_id":"r_7f3a","stage":"build","status":"log","line":"qcc -Vgcc_ntox86_64 ..."}
{"run_id":"r_7f3a","stage":"test","status":"check","check":{...}}
{"run_id":"r_7f3a","stage":"report","status":"finished","result":"pass","duration_ms":38211}
```

- The stages are `validate`, `generate`, `build`, `deploy`, `start`, `test`, `stop` and `report`.
- Only one run uses the target at a time. A second request is queued, and the queue is shown to the user.
- The 20 most recent runs are kept in memory and saved to `build/runs/`.

---

## 8. Web dashboard

**Frontend:** React, TypeScript and Vite, with a lightweight component library (shadcn/ui or Mantine) and Monaco for the code and YAML editors.
**Backend:** FastAPI inside the same Python package, served by `resmgr serve`. In production the built frontend is served from the same port.

### 8.1 Screens

1. **Device editor**
   - A form view and a YAML view, kept in sync both ways and validated live against the JSON Schema.
   - Template picker: thermo, doorlock, led or blank.
   - The **"Describe it" box** for the AI assistant: type a sentence, click *Draft*, and the result loads into the editor, highlighted for review.
2. **Code preview.** Tabs for the driver, header, test client, Makefile and README, all read-only and syntax-highlighted. They regenerate when the spec changes.
3. **Run.** A single *Run on QNX* button. A stage timeline (validate → … → report) updates live, with a scrolling log panel and the driver's output.
4. **Report.** A pass/fail summary with a table of every check showing expected, actual and time taken. Includes a link to download `report.json`.
5. **Target status.** Shown in the header: a connected or disconnected indicator, the QNX version and the ping time, polled every 10 seconds.

### 8.2 API

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Server health |
| `GET /api/target` | Target status (cached `check`) |
| `GET /api/templates` · `GET /api/templates/{name}` | Example specs |
| `POST /api/spec/validate` | Validate a spec and return structured errors |
| `POST /api/generate` | Return the generated files as JSON (`{path: content}`) |
| `GET /api/schema` | The device spec JSON Schema, for live validation in the YAML editor |
| `POST /api/runs` | Queue a run (`run`, or `test` to reuse the existing build). Returns the `run_id` and its place in the queue |
| `GET /api/runs` | Recent runs, newest first |
| `GET /api/runs/{id}/events` | Stream the run's events (SSE). Each event has a sequence number, so a reconnecting browser can resume with `Last-Event-ID`. An `end` event closes the stream |
| `GET /api/runs/{id}` | Status, plus the full report once finished |
| `GET /api/runs/{id}/report.json` | Download the report |
| `POST /api/ai/draft` | Turn a description into a draft spec and its validation result |

The server takes specs as text only, never as file paths, and caps them at 64 KB. It writes only under its output folder, and it listens on 127.0.0.1 unless told otherwise. Runs execute one at a time, in order, on one worker thread.

**Acceptance criteria**
- The full demo flow (describe → draft → review → run → report) works from the dashboard, in a Windows browser connected to the server in WSL.
- The dashboard looks polished at 1920×1080, which is the size we record the demo video at.
- If the target is disconnected, the Run button is disabled and a clear reason is shown.

---

## 9. AI assistant

- **What it does:** turns a plain-English device description into a draft YAML spec. It never generates C code.
- **Model:** the Claude API, with the model set in configuration (default `claude-opus-5-5`). The key comes from `ANTHROPIC_API_KEY`.
- **How it is grounded:** the prompt includes the JSON Schema, the three example specs, and the encoding rules. The output must be a single YAML document.
- **Validation loop:** the draft goes through the same validator as everything else. If it fails, the errors are sent back to the model **once** for a correction. If it still fails, the draft is returned with its errors shown, ready for the user to fix.
- **Kept honest:** the response includes a short note listing any assumptions the model made (for example *"assumed the lock starts locked"*). The note is shown beside the draft.
- **Works without AI:** if no API key is set, or there is no network, the *Describe it* box explains this and the rest of the product works normally.
- **Prompt file:** the system prompt lives in `resmgr_studio/ai/prompts/draft_spec.md`, written in the same professional tone as these docs.

**Acceptance criteria**
- At least 8 out of 10 varied test descriptions (sensors, actuators, counters, toggles) produce a spec that validates, either directly or after the one correction.
- The three demo descriptions produce valid specs that pass on QNX.
- With the network disconnected, every other feature still works.

---

## 10. Repository layout

```
qnx-hackathon/
├── resmgr_studio/                # Python package
│   ├── cli.py
│   ├── spec/                     # Pydantic models, loader, validator, JSON Schema export
│   ├── generator/
│   │   ├── render.py
│   │   └── templates/            # *.c.j2, *.h.j2, Makefile.j2, README.md.j2
│   ├── target/                   # ssh runner, target configuration
│   ├── pipeline.py               # stages and events
│   ├── ai/                       # drafter and prompts/
│   └── server/                   # FastAPI app
├── dashboard/                    # React + TypeScript + Vite
├── examples/                     # thermo.yaml, doorlock.yaml, led.yaml
├── scripts/qnx-vm/               # build-image.sh, start-vm.sh, stop-vm.sh
├── schema/                       # device-spec.schema.json (generated)
├── tests/                        # pytest: spec, generator golden files, CLI, pipeline (target mocked)
├── docs/                         # prompts, tutorial, architecture
├── .claude/specs/                # specifications
├── pyproject.toml
├── LICENSE                       # MIT
└── README.md
```

**Where things run:** the whole tool runs **inside WSL Ubuntu 24.04**, where the QNX SDP and QEMU are installed. The dashboard is opened from a Windows browser at `http://localhost:8000` (WSL forwards localhost automatically).

---

## 11. Non-functional requirements

| Area | Requirement |
|---|---|
| Speed | Full pipeline in under 60 s with QEMU running. Code generation alone in under 1 s. |
| Reliability | Ten consecutive runs on each example with no failures and no leftover processes. Checked by `scripts/reliability_check.py`, which also runs the fault drills |
| Driver faults | A driver that crashes, hangs or never registers is a **failure (exit 1)**, not a connection error. The message says what happened, such as *exited with status 1 before registering*, *crashed with SIGSEGV*, or *stopped answering after 'write_valid_1'* |
| Works offline | Everything except the AI assistant works with no network connection |
| Clarity | Every user-facing error names the problem and the next step to take |
| Testing | Host-side pytest suite (spec, generator, CLI, pipeline with a mocked target), run with `pytest` |
| Documentation | README (with a quick start of 5 steps or fewer), tutorial, architecture diagram, and a GIF or screenshot of the dashboard |
| Licensing | MIT. No QNX licence keys, serial numbers or SDP files in the repository |

---

## 12. Tutorial (bonus prize entry)

**Title:** *Build and verify your first QNX resource manager in five minutes*
**Location:** `docs/tutorial.md`, with screenshots.

1. What a resource manager is, and why QNX uses them (with a short diagram).
2. Write the `thermo` spec step by step.
3. Generate it, and walk through the key parts of the generated C code (`resmgr_attach`, `io_read` with offsets, `io_devctl`).
4. Build it with `qcc` and run it on QNX in QEMU, then use it from the shell with `cat` and `echo`.
5. Run the automatic verification and read the report.
6. Extend it: add a `devctl` command and re-run.

**Acceptance criteria:** someone else can follow it from start to finish on a fresh setup and get every check passing.

---

## 13. Delivery plan

| When (PKT) | Milestone | Done when |
|---|---|---|
| **13 Dec, evening** | Environment: SDP 8.0 installed, QEMU booting, ssh working. Spec models and generator for `thermo` | A hand-built `thermo` driver runs on QNX and `cat /dev/thermo` works |
| **14 Dec, morning** | Generator complete for all types, verification client, target runner, CLI | `resmgr run` passes on all three examples |
| **14 Dec, afternoon** | FastAPI backend, pipeline events, dashboard (editor, preview, run, report) | Full flow works from the browser |
| **14 Dec, night** | AI assistant, reliability pass (10× runs), README | Every acceptance criterion in sections 2–9 is met |
| **15 Dec, by 2 PM** | Tutorial, architecture diagram, polish. **Feature freeze at 2 PM** | Tutorial followed from scratch successfully |
| **15 Dec, 2–8 PM** | Demo video (under 3 minutes), public repo, Devpost write-up, **submit** | Devpost confirms the submission |

If the plan slips, reliability and the demo path come first. Polish waits until they are solid.

---

## 14. Open questions

### Settled during environment setup (13 Dec)

1. **QEMU networking and ssh. Settled.**
   - `mkqnximage --ssh-ident=<key>.pub` builds an image that starts `sshd` and lets root log in with that key.
   - The SDK's own launcher (`mkqnximage --run`) wants a network bridge, which needs `sudo`. We use `mkqnximage` only to build the image, and boot it ourselves with QEMU user-mode networking, forwarding `127.0.0.1:2222` to the VM's port 22.
   - No sudo is needed. The guest gets its address by DHCP, and the `target.yaml` defaults stand as written.
   - The steps are scripted in `scripts/qnx-vm/`. Boot to ssh takes about 15 s with KVM.
2. **Toolchain variant. Settled.**
   - `qcc -Vgcc_ntox86_64` (GCC 12.2.0) produces x86_64 binaries that run on the image. `uname` reports `QNX 8.0.0 x86pc x86_64`.
   - Binaries copy across with plain `scp`, so the legacy `-O` flag isn't needed. Running from `/tmp` is fine.
3. **Unknown `devctl` commands. Settled: the spec was wrong.**
   - The first run on real QNX showed the error an unknown command must give.
   - The QNX 8.0 `devctl()` documentation lists `ENOTTY` ("the device doesn't support the dcmd command") and does not list `ENOSYS`.
   - The generated driver now returns `ENOTTY`, and §3 and §4 have been updated.
   - **Result:** all three examples and all seven template variants pass every check on QNX 8.0.

### Still open

4. **Claude API key:** confirm a key is available for the AI assistant.
5. **Hackathon rules:** confirm the exact submission requirements on the official Devpost rules page (video length, licence, eligibility of the tutorial).

---

## 15. Out of scope

- Real hardware access: registers, interrupts, DMA or `mmap` of device memory.
- Multi-threaded resource managers, multiple paths per driver, and directory or filesystem-style managers.
- Targets other than QNX 8.0 x86_64 on QEMU (for example Raspberry Pi).
- Safety certification or production-readiness claims.
