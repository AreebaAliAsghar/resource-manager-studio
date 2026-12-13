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

## Step 11: AI assistant

**Implements:** spec §9

- `resmgr_studio/ai/prompts/draft_spec.md`, the system prompt, grounded in the schema and the example specs.
- The drafter: one correction attempt after validation, an assumptions note, and a graceful message when no key or network is available.
- The `resmgr draft` command, the `/api/ai/draft` endpoint, and the *Describe it* box in the dashboard.
- An evaluation over 10 varied descriptions.

**Done when:** at least 8 of the 10 descriptions produce valid specs, the three demo descriptions pass on QNX, and everything else still works offline.

---

## Step 12: Documentation and tutorial

**Implements:** spec §11, §12

- A README with a quick start of five steps or fewer, a screenshot or GIF, the architecture diagram and the requirements.
- `docs/tutorial.md`, following the outline in §12, with screenshots.
- `docs/architecture.md`.

**Done when:** the tutorial has been followed from start to finish on a clean checkout, with every check passing.

---

## Step 13: Submission kit

**Implements:** spec §13 (final milestone)

- A demo video script that follows the story in `product-vision.md`, with timing for each beat (under three minutes in total).
- Devpost text: tagline, the problem, what it does, how we built it, challenges, what we learned, what's next, and the technologies used.
- A final check that the repository is public, the licence is in place, and no secrets are committed.
- A checklist against the official hackathon rules.

**Done when:** the video is recorded and uploaded publicly to YouTube, and Devpost confirms the submission.

---

## Schedule

| Time (PKT) | Steps |
|---|---|
| 13 Dec, now → night | 1–4 (while the SDP installs), then 5 |
| 14 Dec, morning | 6–8 |
| 14 Dec, afternoon | 9–10 |
| 14 Dec, night | 11 |
| 15 Dec, by 2 PM | 12, then **feature freeze** |
| 15 Dec, 2–8 PM | 13 and **submit** |

If we fall behind, the order of priority is: steps 1–8 (the working core on QNX), then 12–13 (documentation and submission), then 9–11 (dashboard and AI). The full scope stays the goal, and this order only decides what gets attention first.

---

## Next action

Steps 1–10 are complete. Begin **Step 11: AI assistant**, then stop at its approval gate.
