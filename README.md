# ResMgr Studio

**Contract testing for QNX resource managers.**

Write down what a QNX driver promises in a short YAML contract. ResMgr Studio turns that contract into a test client and runs it on real QNX 8.0. The same tests check:
- a driver generated from the contract
- a driver you wrote yourself

When a driver breaks a promise, you see the check, the contract line, the expected and actual result, and whether the driver kept running.

> **Crash fuzzers find drivers that crash. ResMgr Studio also finds drivers that keep running but break their promises.**

![A hand-written driver with an off-by-one bug. The violation card points to line 16 of the contract, max: 125, and the line is highlighted in the editor.](docs/images/dashboard-violation.png)

*A hand-written `/dev/thermo` driver, built with a planted off-by-one bug and checked on QNX 8.0. The driver never crashed. It accepted 126 when the contract says the maximum is 125. The card shows the contract line it broke, and clicking it highlights that line in the editor.*

---

## The problem

On QNX, almost every driver and system service is a **resource manager**. It's a process that registers a path such as `/dev/thermo`. Programs then use that path with `open()`, `read()`, `write()` and `devctl()`, and each call reaches the driver as a QNX message.

Testing one is mostly manual. You build the driver, copy it to a target and start it. Then you write a throwaway client, poke at it from the shell, and check the replies by eye, and you repeat all of that after every change. The bugs that slip through are rarely crashes. They're usually quiet mistakes:
- a range check that is off by one
- the wrong `errno`
- a missing payload-size check that only fails on a short message

A crash detector can't see the first two, because the driver answers quickly and stays up.

## What ResMgr Studio does

1. **You write a contract.** Here's an example: `/dev/thermo` holds a temperature from −40 to 125. `cat` prints it. `GET_TEMPERATURE` returns it. An unknown `devctl` fails with `ENOTTY`. A short payload fails with `EINVAL` and leaves the state unchanged.
2. **It derives the checks.** Every promise becomes a check that has an expected outcome. The thermo contract gives 24 checks covering basics, read, write, devctl, ranges and robustness, including 8 clients at the same time.
3. **It runs them on QNX.** The driver is built with `qcc`, copied to QNX 8.0 and started. The test client runs on QNX next to it and sends real `read`, `write` and `devctl` messages. Then the driver is stopped and the target is left clean.
4. **It explains every failure.** Each failure names:
   - the contract term and the YAML line it checks
   - what was expected and what happened
   - whether the driver kept running, crashed (with the signal) or stopped answering

   You also get a coverage map of every promise, a JSON report, a conformance certificate and JUnit XML for CI.

The **same test client binary**, identified by its SHA-256 hash, checks every implementation of a contract. That's why results from a generated driver and a hand-written one can be compared like for like.

## Results on QNX 8.0

From a fresh clone, on QNX 8.0.0 x86_64 in QEMU:

| Driver | Result | What the report says |
|---|---|---|
| Generated from `thermo.yaml` | **PASS** 24/24 in 2.3 s | 16 of 16 promises verified |
| Hand-written reference driver | **PASS** 24/24 in 1.8 s | 16 of 16 promises verified |
| …with `-DBUG_RANGE` | **FAIL** 1 check | `write_above_max`: expected `EINVAL; 125`, got `EOK; 126`. Contract line 16, `max: 125`. *The driver kept running.* |
| …with `-DBUG_ERRNO` | **FAIL** 2 checks | Both range checks for `SET_THRESHOLD` returned `ERANGE` instead of `EINVAL`. Lines 20 and 21 |
| …with `-DBUG_SHORT_CRASH` | **FAIL** 1 check, 6 skipped | `robust_short_SET_THRESHOLD`: *the driver crashed with SIGSEGV (memory fault) while handling this request* |
| …with `-DBUG_HANG` | **FAIL** | *The driver stopped answering after `devctl_get_GET_TEMPERATURE`.* The watchdog stopped it after 20 s, and the target was left clean |
| Generated `doorlock`, `led` | **PASS** | 12/12 and 15/15 promises verified |

The first two planted bugs never crash the driver. Only a check that compares replies with the contract can catch them.

## Quick start

You need Linux (or Windows with WSL2 running Ubuntu 24.04), Python 3.12, QNX SDP 8.0 and QEMU. Setting up the QNX target takes about an hour the first time, mostly downloading the SDP. Follow [`docs/qnx-environment-setup.md`](docs/qnx-environment-setup.md).

```bash
# 1. Install
git clone https://github.com/AreebaAliAsghar/resource-manager-studio.git
cd resource-manager-studio
python3 -m venv .venv && source .venv/bin/activate && pip install .

# 2. Start the QNX 8.0 VM (build the image once with scripts/qnx-vm/build-image.sh)
source ~/qnx800/qnxsdp-env.sh
scripts/qnx-vm/start-vm.sh && resmgr target check

# 3. Generate a driver from the contract and check it on QNX
resmgr run examples/thermo.yaml

# 4. Check a hand-written driver against the same contract
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c

# 5. Plant a bug and watch the contract catch it
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c --cflags "-DBUG_RANGE"
```

To use the dashboard, build it once (Node.js 22 or newer) and serve it:

```bash
(cd dashboard && npm ci && npm run build)
resmgr serve            # open http://localhost:8000
```

The tutorial walks through all of this step by step: [**Write a QNX resource manager and check it against a contract**](docs/tutorial.md).

## The dashboard

| | |
|---|---|
| ![Generated driver passing 24 of 24 checks on QNX 8.0](docs/images/dashboard-generated-pass.png) | ![Coverage map: 16 promises, all verified](docs/images/dashboard-coverage.png) |
| **Generated mode.** Edit the contract as a form or as YAML. The C code is regenerated as you type, and one click builds it, runs it on QNX and streams the checks. | **Coverage.** Every promise in the contract is listed with its YAML line and its status: verified, broken, not reached, or not verifiable. |
| ![The driver crashed with SIGSEGV while handling a short payload](docs/images/dashboard-crash.png) | ![The generated and hand-written drivers compared, check by check](docs/images/dashboard-compare.png) |
| **My driver.** Open your own `.c` file, or load the reference driver. The fault lab turns on planted bugs. Here a short payload crashed the driver, and the card names the signal. | **Compare.** The generated and hand-written runs side by side, checked by the same test client binary, with the differences highlighted. |

## Commands

| Command | What it does |
|---|---|
| `resmgr init` | Create a starter contract (`thermo`, `doorlock`, `led` or `blank`) |
| `resmgr validate` | Check a contract and explain each problem in plain words, for example `state[1].initial: 200 is above this field's max (125)` |
| `resmgr generate` | Generate the C resource manager, the contract header, the test client and a Makefile |
| `resmgr run` | Validate, generate, build, deploy, start, test, stop and report, all in one step |
| `resmgr contract` | Write what you need to implement a contract by hand: `<name>_devctl.h` and `CONTRACT.md` |
| `resmgr check` | Build your driver with `qcc` and check it on QNX with the same test client. Writes a certificate; `--junit` adds JUnit XML |
| `resmgr serve` | Start the dashboard and its API |
| `resmgr target init` / `check` | Write `target.yaml`, and confirm that the target is QNX 8.0 on x86_64 |

`build`, `deploy` and `test` run the pipeline only up to that stage. The pipeline commands, `validate`, `generate` and `contract` accept `--json`.

Exit codes are the same for every command, so scripts and CI can rely on them:

| Code | Meaning |
|---|---|
| 0 | Passed |
| 1 | A check failed, or the driver crashed or hung |
| 2 | The contract is invalid |
| 3 | The build failed |
| 4 | The target could not be reached |

## How it uses QNX

- **Native resource managers.** Generated drivers use `resmgr_attach()`, `iofunc` defaults, a `dispatch` loop, offset-aware `io_read`, size-checked `io_write` and `resmgr_msgread()`.
- **`devctl` commands.** They are encoded with `__DIOF`, `__DIOT` and `__DION` on `_DCMD_MISC` in a shared contract header. Unknown commands return `ENOTTY`, which is QNX's documented error for an unsupported command.
- **Message passing on the target.** The test client runs on QNX next to the driver, so every check is a real message to the driver, not a simulation. That includes 8 clients sending requests at the same time.
- **Process-level fault diagnosis.** A small supervisor on the target records how the driver ended.
  - A crash is reported with its signal, for example SIGSEGV.
  - A hang is caught by a watchdog. It kills the test client and the driver, so the run always finishes.
  - A driver that never registers its path is reported as such.
  - The client knows the driver has stopped when its path disappears, not just from a broken connection.
- **The QNX toolchain.** `qcc -Vgcc_ntox86_64` builds the driver and the test client, which then run on QNX SDP 8.0 in QEMU.

## Architecture

```mermaid
flowchart LR
    C["Contract<br/>thermo.yaml"] --> V["Validate<br/>(Pydantic)"]
    V --> G["Generate<br/>(Jinja2 templates)"]
    G --> H["Contract header<br/>thermo_devctl.h"]
    G --> T["Test client<br/>thermo_test.c"]
    G --> D1["Generated driver<br/>thermo_resmgr.c"]
    D2["Your driver<br/>my_driver.c"] --> B
    H --> B["Build with qcc"]
    T --> B
    D1 --> B
    B -->|scp| Q
    subgraph Q ["QNX 8.0 in QEMU"]
        direction TB
        S["Supervisor"] --> R["Driver<br/>/dev/thermo"]
        TC["Test client"] -- "open / read / write / devctl" --> R
    end
    Q -->|"one JSON line per check, over ssh"| P["Report · coverage · certificate · JUnit"]
    P --> CLI["CLI"]
    P --> UI["Dashboard<br/>(FastAPI + SSE, React)"]
```

The same diagram is also available as an image: [`docs/images/architecture.png`](docs/images/architecture.png).

[`docs/architecture.md`](docs/architecture.md) describes each part, the contract language and the design choices.

## Limits

- Results mean *verified against the declared contract*, not *proven correct*. A promise the contract doesn't make isn't checked.
- The contract language describes simple state devices:
  - text `read` and value `write`
  - `get`, `set` and `action` devctl commands
  - typed state with ranges
  - robustness promises

  Storage, serial and network drivers need a richer language.
- Drivers are single-threaded and simulated in software. They don't touch registers, interrupts or DMA.
- The target is QNX 8.0 x86_64 in QEMU.

## Project layout

```
resmgr_studio/       Python package: CLI, contract model, generator, target runner, API server
  generator/templates/   Jinja2 templates for the driver, header, test client, Makefile, README
examples/            thermo, doorlock and led contracts, plus a hand-written thermo driver with planted bugs
dashboard/           React + TypeScript dashboard (Vite, Mantine, Monaco)
scripts/qnx-vm/      Build, start and stop the QNX 8.0 VM in QEMU, with no sudo needed
tests/               pytest suite: host tests plus live tests on QNX
docs/                Tutorial, architecture, QNX setup, comparison, plan
```

## Development

```bash
pip install -e ".[dev]"
pytest                                   # 290 host tests (QNX target mocked)
RESMGR_LIVE_TARGET=1 pytest tests/test_target_live.py   # live tests on the QNX VM
(cd dashboard && npm test && npm run typecheck)
python scripts/reliability_check.py      # repeated runs, fault drills and planted-bug drills on QNX
```

## License

[MIT](LICENSE). No QNX licence keys, serial numbers or SDP files are included. You need your own QNX SDP 8.0 licence; a free non-commercial licence is available from QNX.

Built for the QNX Global Hackathon 2026 (Developer Tooling & Host Tools).
