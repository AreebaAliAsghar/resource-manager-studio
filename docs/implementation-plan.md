# Implementation Plan: ResMgr Studio

> **Purpose of this document.** This prompt describes how we will build ResMgr Studio, following the approved specification in `.claude/specs/product-spec.md`. The work is split into small, reviewable steps. Each step ends at an **approval gate**: Claude shows what was built and how it was checked, and the next step begins only after explicit approval.

---

## Working agreement

- **The spec is the contract.** Each step implements specific sections of `product-spec.md`. If a step reveals that the spec needs to change, we update the spec first, get it approved, and then continue.
- **Small steps, each one verified.** Every step leaves the project in a working state and comes with its own checks: tests, commands to run, or output to inspect.
- **Approval gates.** At the end of each step, Claude summarises:
  - what changed,
  - how it was verified,
  - anything that is still open.

  Claude then waits for approval before starting the next step.
- **Commits.** After each approved step, the work is committed with a clear message, so we can always return to a known-good state.
- **QNX-dependent work waits for the environment.** Steps 1 to 4 run on the host alone and can proceed while QNX SDP 8.0 is installing. From step 5 onwards, everything depends on QNX working in QEMU.
- **No secrets in the repository.** QNX serial numbers, licence files, SDP files and API keys never get committed.

---

## Step 1: Project foundation

**Implements:** spec §10 (repository layout), §11 (licensing)

- Initialise the repository on a `main` branch, with a `.gitignore` covering Python, Node, build output, QNX SDP files, keys and `.env` files.
- `pyproject.toml` for the `resmgr_studio` package (Python 3.12), with dependencies: Typer, Rich, Pydantic, Jinja2, PyYAML, FastAPI, Uvicorn, Anthropic; plus pytest for development.
- An empty package skeleton with the module layout from the spec, and a `resmgr` entry point that prints its version.
- An MIT `LICENSE` and a placeholder `README.md`.
- A Python virtual environment inside WSL Ubuntu.

**Done when:** `resmgr --version` runs inside WSL and `pytest` runs (with no tests yet).

---

## Step 2: Device specification and validation

**Implements:** spec §2

- Pydantic models for the device spec, covering every field, type and rule in §2.3.
- Cross-reference checks: command fields, `read.format` placeholders, `initial` and `value` types, and the 256-byte limit on rendered output.
- Clear error messages that give the YAML path and a suggested fix (including "did you mean…" suggestions).
- The three example specs, `examples/thermo.yaml`, `doorlock.yaml` and `led.yaml`.
- JSON Schema exported to `schema/device-spec.schema.json`.
- The `resmgr init` and `resmgr validate` commands.
- At least 15 tests for invalid specs, plus tests that the examples are valid.

**Done when:** all three examples validate, every invalid case is rejected with a precise message, and the tests pass.

---

## Step 3: Code generator (driver, header, build files)

**Implements:** spec §3

- Jinja2 templates for `<name>_resmgr.c`, `<name>_devctl.h`, the `Makefile` and the `README.md`.
- Handlers for `io_read` (honouring offsets), `io_write` (bounded, validated parsing) and `io_devctl` (get, set and action commands), for every supported state type.
- Clear, teaching-quality comments throughout the generated code.
- Output that is identical every time for the same spec.
- Golden-file tests for all three examples.
- The `resmgr generate` command.

**Done when:** all three examples generate, the golden tests pass, and the generated code reads cleanly on review. Compiling it on QNX is confirmed in step 5.

---

## Step 4: Verification client

**Implements:** spec §4

- A Jinja2 template for `<name>_test.c` that generates every check listed in §4.1 from the spec.
- Automatic choice of sample values for each type.
- JSON-lines output with a final summary line, and exit codes.
- A host-side parser for the client's output (used later by the pipeline), with tests.

**Done when:** test clients generate for all three examples and the output parser is tested.

---

## Step 5: Environment checkpoint (needs QNX)

**Implements:** spec §14 (open questions)

Done together, because it involves the installed SDP:

- Confirm QNX SDP 8.0 is installed and `source qnxsdp-env.sh` sets up `qcc`.
- Build and boot a QEMU image with `mkqnximage`, with ssh enabled.
- Find the VM's address and ssh port, and set up key-based login.
- Compile the generated `thermo` driver and test client by hand with `qcc -Vgcc_ntox86_64`, copy them over, and run them on QNX.
- Update the spec with the answers to the open questions (networking defaults, toolchain variant).

**Done when:** `cat /dev/thermo` prints `22` on QNX, and the test client runs with every check passing. **This is the most important milestone of the project.**

---

## Step 6: Target runner

**Implements:** spec §5

- `target.yaml` configuration and the `resmgr target init` / `check` commands.
- `deploy`, `start` (waiting until the path exists), `test` (streaming results), `stop` (with a fallback to `SIGKILL`) and `logs`.
- Guaranteed clean-up on failure, and removal of a driver left over from an earlier run.
- Error messages that name the setting to check.
- Unit tests with a mocked ssh layer.

**Done when:** `resmgr target check` succeeds against QEMU, and deploy → start → test → stop works for `thermo`.

---

## Step 7: Pipeline, events and the complete CLI

**Implements:** spec §6, §7

- The `Pipeline` class with all eight stages and structured events.
- Rich output for the CLI, and `--json` mode.
- The `build`, `deploy`, `test` and `run` commands, all exit codes, the QNX environment check, and `report.json`.
- A one-run-at-a-time lock on the target, plus run history in `build/runs/`.

**Done when:** `resmgr run examples/<name>.yaml` passes for all three examples, each in under 60 seconds.

---

## Step 8: Reliability pass

**Implements:** spec §11

- Ten consecutive `resmgr run` passes for each example, with no failures and no leftover processes.
- Deliberate fault tests: target unreachable, a broken template, an invalid spec, and a driver crash. Each must give a clear message and the correct exit code.
- Fix whatever the pass reveals.

**Done when:** all 30 runs pass and every fault case behaves as specified.

---

## Step 9: Dashboard backend

**Implements:** spec §8.2

- A FastAPI app with every endpoint in §8.2.
- Server-Sent Events streaming of pipeline events, and a queue for concurrent run requests.
- A cached target status.
- The `resmgr serve` command, which also serves the built frontend.
- API tests with a mocked target.

**Done when:** a full run can be started and followed through the API alone, using `curl`.

---

## Step 10: Dashboard frontend

**Implements:** spec §8.1

- A React + TypeScript + Vite app with a lightweight component library and Monaco editors.
- The screens: device editor (form and YAML kept in sync, live validation, templates), code preview, run timeline with logs, report and target status.
- A polished look at 1920×1080 for the demo recording.

**Done when:** the complete flow works in a Windows browser at `http://localhost:8000`.

---

> **Revision 2 (13 Dec).** After finding resmgr-kit (a generator) and resfuzz (a fuzzer) in the same hackathon, the spec was revised: the YAML spec becomes an executable contract that also checks **hand-written** drivers. Steps 11–12 below replace the AI assistant. Docs and submission move to steps 13–14.

## Step 11: Contract terms and contract-aware checks

**Implements:** spec §2.3–2.5, §3.3, §4

- Contract terms:
  - `min`/`max` for numeric fields, enforced by the generated driver and exported as constants in the contract header.
  - The `robustness` section with its defaults, and validation rules for both.
- The test client:
  - range checks, and the robustness checks (oversized write, short payloads, unknown commands, read-only descriptor, concurrent clients), each followed by a liveness re-read;
  - every check carries its `group` and `contract` term;
  - after a driver dies, the check that caused it fails and every remaining check is skipped.
- The host maps each contract term to its YAML line, and builds the coverage map in the report.
- Examples updated with ranges; golden files refreshed; the CLI prints the contract line for failed checks.
- The client error when a driver dies mid-request is confirmed on QNX 8.0 (spec §15, question 5).

**Done when:** all three examples pass every extended check on QNX 8.0, the reliability script still passes, and a sabotaged generated driver shows the failed contract line.

**Status: done (14 Dec 2026).** On QNX 8.0: thermo 24/24, doorlock 18/18, led 29/29, and every contract promise is verified. The reliability script passes, with two new drills: an off-by-one range bug (only `write_above_max` fails, `EINVAL; 125` → `EOK; 126`), and a crash on a short payload (the check that caused it fails; the 6 checks after it are skipped). A driver that dies mid-request gives the client `ESRCH`.

---

## Step 12: Checking hand-written drivers

**Implements:** spec §6, §9 (the core of revision 2)

- `resmgr contract` (the contract header plus `CONTRACT.md`) and `resmgr check` with the `.c` and `Makefile` build forms, `--cflags` and `--args`.
- The report records the implementation, the source hashes, the contract hash and the test-client hash.
- A **conformance certificate** that ties those hashes to the QNX version and the verdict, and `--junit` output so a contract can gate CI (see `docs/competitive-comparison.md`, section 4).
- `examples/handwritten/thermo/thermo_driver.c`, written independently in a different style, with the planted bugs `BUG_RANGE`, `BUG_ERRNO`, `BUG_SHORT_CRASH` and the optional `BUG_HANG`.
- Planted-bug drills added to `scripts/reliability_check.py`; pipeline tests for the check mode with the fake QNX.

**Done when:**
- the clean reference driver passes every check on QNX;
- the generated driver passes the same contract with the same test-client hash;
- each planted bug fails exactly as in spec §9.2, in 5 out of 5 runs.

**Status: done (14 Dec 2026).** On QNX 8.0 the hand-written driver passes 24/24, both as a single `.c` file and through its Makefile. The generated driver passes the same contract, and the two runs used a byte-identical test client. Each planted bug was caught 5 out of 5 times (`BUG_HANG` once, as it takes 20 s). `BUG_ERRNO` is caught by both range-edge checks, because the wrong code is returned on both sides of the range; spec §9.2 now says so.

---

## Step 13: Dashboard for contract checking

**Implements:** spec §10

In priority order:
1. **Contract violation cards:** the failed check, the contract line (highlighted in the YAML editor), the expected and actual results, and the driver's fate.
2. **Driver source:** a *My driver* mode, loading the reference driver, and a **fault lab** to switch planted bugs on and off. Adds the API's `driver` field and `/api/drivers/reference`.
3. **Compare:** the generated and hand-written runs side by side.
4. **Coverage map**, plus range and robustness inputs in the form.

**Done when:** the full demo flow works in a Windows browser on real QNX:
1. the generated driver passes;
2. the reference driver passes;
3. each planted bug is caught and shown on a violation card.

**Status: done (14 Dec 2026).** Tested in Edge at 1920×1080 against the live server and QNX 8.0. The generated driver and the reference driver both pass 24/24, and the coverage map shows all 16 promises verified. Each planted bug was caught and shown on a card:
- `BUG_RANGE`: one card on `state[0].max`, line 16.
- `BUG_ERRNO`: two cards, `ERANGE` instead of `EINVAL`.
- `BUG_SHORT_CRASH`: one card saying "crashed with SIGSEGV", with 6 later checks skipped.
- `BUG_HANG`: a watchdog card, "stopped answering after 'devctl_get_GET_TEMPERATURE'".

Clicking a card's contract line opens the YAML editor with that line highlighted. Compare shows the same test client binary in both columns and marks the checks that differ. There were no browser errors and no external requests, and no drivers were left running on the target.

---

## Step 14: Documentation and tutorial

**Implements:** spec §12, §13

- A README with a quick start of five steps or fewer, a screenshot or GIF, the architecture diagram, the positioning table and the requirements.
- `docs/tutorial.md`, following the outline in §13, with screenshots.
- `docs/architecture.md`.

**Done when:** the tutorial has been followed from start to finish on a clean checkout, with every check passing.

**Status: done (14 Dec 2026).**
- The README is written for judges. It leads with the contract-testing claim, a screenshot of a violation linked to its contract line, real results on QNX 8.0, a five-step quick start, a section on how the project uses QNX, a Mermaid architecture diagram, and the limits.
- `docs/tutorial.md` follows the §13 outline, and every output in it was copied from a real run.
- `docs/architecture.md` covers the pipeline, how promises become checks, the test client, the runner (supervisor, watchdog), the certificate, the dashboard API and the design choices.
- Five dashboard screenshots are in `docs/images/`.
- The tutorial was followed word for word on a fresh clone with a fresh virtual environment, and every step behaved as written:
  - contract validation, including the deliberate mistake
  - generate and `make`
  - the manual `cat`/`echo`/`pidin`/`slay` session on QNX
  - `resmgr run` passed 24/24
  - `resmgr contract`, and `resmgr check` passed 24/24 with the same test client binary
  - the break-and-fix exercise: 1 failure at line 11, then a pass
  - the `BUG_ERRNO` and `BUG_HANG` flags
  - doorlock, led and `resmgr init`
- No drivers were left running on the target.
- All three Mermaid diagrams render.
- Small fixes along the way:
  - The CLI headline for a hang now reads "stopped answering after N passing checks".
  - The tagline in the CLI, API, page and package metadata now describes contract testing.

---

## Step 15: Submission kit

**Implements:** spec §14 (final milestone)

- A demo video script that follows the story in `product-vision.md`, with timing for each beat (under three minutes in total).
- Devpost text: tagline, the problem, what it does, how we built it, challenges, what we learned, what's next, and the technologies used.
- A final check that the repository is public, the licence is in place, and no secrets are committed.
- A checklist against the official hackathon rules.

**Done when:** the video is recorded and uploaded publicly to YouTube, and Devpost confirms the submission.

---

## Schedule

| Time (PKT) | Steps |
|---|---|
| 13 Dec | 1–10 **done** |
| 13 Dec, night | 11 |
| 14 Dec, morning | 12 |
| 14 Dec, afternoon–evening | 13 |
| 15 Dec, by 2 PM | 14, then **feature freeze** |
| 15 Dec, 2–8 PM | 15 and **submit** |

If we fall behind, the order of priority is:
1. Steps 11–12: the hand-written driver passing the same contract, and the three planted bugs caught on QNX.
2. Steps 14–15: documentation and submission.
3. Step 13: dashboard additions, violation cards first.

---

## Next action

Steps 1–14 are complete. Once Step 14 is approved, begin **Step 15: Submission kit**, then stop at its approval gate.
