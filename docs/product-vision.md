# Product Vision: ResMgr Studio

> **Purpose of this document.** This is the starting prompt for the project. It explains what we are building, why it matters, and what a successful result looks like. The detailed product specification in `.claude/specs/product-spec.md` will be written from this vision, and no code should be written until that spec has been reviewed and approved.

---

## The one-line idea

**Describe a device and get a working, tested QNX driver in about a minute.**

ResMgr Studio turns a short description of a device into a complete QNX resource manager. It then compiles the driver with the real QNX toolchain, runs it on QNX 8.0, and tests it automatically, so the developer ends up with a driver that has been shown to work and not just code that looks plausible.

---

## Context

We are building this for the **QNX Global Hackathon 2026** on Devpost, in the **Developer Tooling & Host Tools** category. Submissions close on **15 December 2026 at 2:00 PM EST** (midnight at the start of 16 December in Pakistan). We are aiming to submit by **8:00 PM PKT on 15 December**, so there is a safety margin.

The work is done by one developer with help from Claude. We are deliberately keeping the **full scope** described below. Because of that, the plan has to stay disciplined: get the core loop working on real QNX first, and polish it afterwards.

---

## The problem

On QNX, almost every driver and system service is a **resource manager**. It is a process that registers a name such as `/dev/thermo`, and other programs then use it like an ordinary file through `open()`, `read()`, `write()` and `devctl()`. This is one of QNX's defining ideas, and every team building on QNX writes resource managers.

Writing one is harder than it needs to be:

- **It is mostly boilerplate.** QNX's own documentation notes that a fully functional resource manager written from scratch can run to *hundreds, if not thousands, of lines of C*. Much of that code is the same plumbing from one project to the next.
- **It is easy to get subtly wrong.** Handling offsets, message sizes, `devctl` payloads and reply codes correctly takes care. Mistakes often surface only at runtime.
- **Testing it is slow.** A developer has to build the driver, copy it to a target, start it, write a client program, and check the behaviour by hand. They repeat this on every change.
- **The existing help is incomplete.** QNX publishes skeleton code, but it is a starting point and not a tool. Earlier generators, such as an old web wizard and the QNX Foundation Classes, are no longer maintained. General AI assistants can draft resource manager code, but nothing tells the developer whether that code compiles or behaves correctly on QNX.

**The gap we are filling is not "writing the code". It is writing the code *and proving it works on real QNX*, automatically.**

---

## Who it is for

1. **Embedded engineers on QNX** (in automotive, robotics, medical and industrial work) who need a new device interface or service quickly and want a clean, correct starting point that has already been tested.
2. **Developers new to QNX** who are learning how resource managers work. The generated code should read like a well-written teaching example, with clear comments that explain each part.
3. **Teams adopting QNX 8.0** who want a consistent, repeatable way to scaffold and verify drivers.

---

## What the product must do

The full scope is listed below. Each item should be specified in detail in the product spec.

1. **Device specification format.** A simple, human-readable YAML file that describes a device: its name, its path (for example `/dev/thermo`), its read and write behaviour, its custom `devctl` commands and their data types, and its permissions.

2. **Code generator.** Turns a specification into a complete, compilable C project for QNX 8.0 that uses the official resource manager libraries (`resmgr`, `iofunc`, `dispatch`). The output includes source code, a build file, a test client and a short README. The generated code must be clean, idiomatic and well commented, because users will read it and learn from it.

3. **Command-line tool (`resmgr`).** A single CLI that covers the whole workflow: create a new spec, generate code, build, deploy to the QNX target, run the tests, and an all-in-one command that does everything in sequence.

4. **QNX target runner.** Connects to QNX 8.0 running in QEMU, copies the built driver across, starts it, and collects its output. It must work reliably on the developer's machine (Ubuntu under WSL2 with KVM).

5. **Automatic verification.** For every specification, generate a test client that exercises each read, write and `devctl` command on the real target, and report clearly which checks passed and which failed.

6. **Web dashboard.** A clean interface where the user can:
   - build or edit a device specification through a form,
   - preview the generated code,
   - run the full generate → build → deploy → test pipeline with one click,
   - watch the results arrive live.

7. **AI assistant.** The user describes a device in plain English, for example *"a door lock that can be locked, unlocked and asked for its current state"*, and the assistant drafts the YAML specification for the user to review and edit. **The AI writes only the specification, never the C code.** The code always comes from the tested templates, so the output stays reliable.

8. **Tutorial.** A step-by-step guide, *"Build and verify your first QNX resource manager in five minutes"*, written as we build. It is part of the submission and is also our entry for the tutorial bonus prize.

---

## What it will not do

Being clear about the limits keeps the scope honest:

- It will not generate drivers for real hardware registers, interrupts or DMA. The generated drivers simulate device behaviour in software, which is the right starting point for development and testing.
- It will not claim safety certification or production readiness. It is a tool for development and learning.
- It will not depend on an internet connection or the AI service for its core workflow. Generating, building, deploying and testing must all work offline.

---

## The demo story (under three minutes)

1. **The problem (about 20 seconds).** Writing a QNX resource manager by hand is slow, repetitive and hard to verify.
2. **Describe it (about 20 seconds).** Type one sentence into the dashboard. The AI drafts the device specification, and we glance over it.
3. **One click (about 40 seconds).** Generate, build with the QNX compiler, and deploy to QNX 8.0 running in QEMU.
4. **Proof on real QNX (about 40 seconds).** A live QNX shell: `cat /dev/doorlock` returns `locked`, a command unlocks it, and reading it again returns `unlocked`.
5. **The test report (about 20 seconds).** Every check passes, and each one is shown individually.
6. **The close (about 20 seconds).** "From an idea to a verified QNX driver in about a minute." Finish on the architecture and who benefits.

---

## How we intend to meet the judging criteria

| Criterion | How ResMgr Studio addresses it |
|---|---|
| **Technological implementation** | Real C resource managers using QNX's native libraries, compiled with the QNX toolchain and run on QNX 8.0 |
| **Design** | One coherent workflow from description to verified driver, through either the CLI or the dashboard |
| **Potential impact** | Saves QNX developers hours on every new driver and gives newcomers working examples to learn from |
| **Innovation and creative use of AI** | AI is used where it is safe (drafting the specification). Correctness comes from templates and automatic tests on real QNX |

Prize targets: **Developer Tooling & Host Tools** (main category), **Best Use of QNX-specific Technologies** (bonus), and **Best Codelab / Tutorial** (bonus).

---

## Technical direction

| Part | Choice |
|---|---|
| Generated drivers | C, using the QNX resource manager libraries |
| Generator and CLI | Python with Jinja2 templates |
| Target | QNX SDP 8.0 on QEMU, under Ubuntu 24.04 in WSL2 with KVM |
| Target connection | ssh / scp into the QNX virtual machine |
| Dashboard | React + TypeScript frontend, FastAPI backend |
| AI assistant | Claude API, plain English to YAML specification |
| Licence | MIT, in a public GitHub repository |

---

## What success looks like

We will consider the project successful when:

- A developer can go from a written description to a driver running on QNX 8.0, with every check passing, in **about a minute**.
- At least **three example devices** (for example a temperature sensor, a door lock and an LED controller) generate, build, run and pass their tests from a clean start.
- The core workflow works **without the AI service**.
- The repository is public and MIT licensed, with clear build and run instructions that someone else could follow.
- The demo video is under three minutes and shows the driver working on real QNX.
- The tutorial is complete and stands on its own.

---

## Next step

From this vision, prepare the detailed product specification at **`.claude/specs/product-spec.md`**. It should cover the specification format, every CLI command, the generated project layout, the target runner, the testing approach, the dashboard screens, the AI assistant's behaviour, the overall architecture, and clear acceptance criteria for each feature. Please share it for review before any implementation begins.
