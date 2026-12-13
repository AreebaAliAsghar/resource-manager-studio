# Competitive Comparison: ResMgr Studio and Related QNX Hackathon Projects

| | |
|---|---|
| **Purpose** | Decide whether ResMgr Studio has a defensible, distinct capability before more code is written |
| **Date** | 14 Dec 2026 |
| **Method** | Each project's own README or Devpost page, read first-hand where possible. Claims are only what the projects say about themselves. Where a page could not be read, this is stated |

---

## 1. The three closest projects

| | resmgr-kit | resfuzz | qshim |
|---|---|---|---|
| **Source** | [GitHub README](https://github.com/Tharun2075/resmgr-kit), read in full | [GitHub README](https://github.com/itulo/resfuzz), read in full | [Devpost](https://devpost.com/software/qshim): **the page refused automated access (HTTP 403)**. Only the search-engine summary was available |
| **In one line** | Generates a resource manager from a YAML spec and tests it on QNX 8.0 in QEMU | Coverage-guided fuzzer for existing resource managers | A shim registered in front of a real driver that forwards requests and can inject faults |
| **Input** | A YAML spec | The driver binary, optionally its devctl header (for a dictionary) and coverage instrumentation | An existing driver path. Unmodified applications open the shim instead |
| **Generates driver code** | Yes. AI can also fill in stubbed handler bodies | No | No |
| **Who declares the expected behaviour** | The spec, but only for the code it generated | **Nobody.** Three built-in oracles: crash, hang, deadline miss | Not stated |
| **How pass/fail is decided** | Generated tests compare results with the spec, for its own generated server | Did the server crash, hang or reply late? No comparison of replies with expected values | Not stated. Fault injection points to testing how **applications** cope with a misbehaving driver |
| **Tests hand-written or existing drivers** | **Not documented.** Its tests are generated alongside its own server | **Yes:** its own `buggy_rm` and unmodified SDP managers (`devc-pty`, `devb-ram`, `mqueue`…) | Sits in front of existing drivers, but the subject under test appears to be the client application |
| **Malformed input** | Not described | Yes, including raw `MsgSend()` messages and wrong lengths, with stateful sequences | Fault injection (details not readable) |
| **Concurrency** | Not described | Not described | Not described |
| **Reproduction and reports** | JUnit XML | Replay on a fresh server, delta-minimised histories, gdb backtraces, HTML/Markdown report | Not readable |
| **Interface** | CLI | CLI and HTML report | Not readable |

Other entries in the same space, for completeness:
- [qnxidl](https://github.com/TuxMo/qnxidl): a YAML-to-C generator. Its README says target verification is *"not implemented"*.
- [pathfuzz](https://devpost.com/software/pathfuzz): measures what one malformed message costs a client, and gives a reproducer.
- [Stand-In](https://github.com/Imagiyy/qnxStand-In--Virtual-QNX-8.0-Device-Replay---Fault-Injection) and [Jolt](https://github.com/mukeshkbj/QNX): replay and fault injection *in front of* drivers, to test the software that uses them.

---

## 2. What ResMgr Studio does that none of them demonstrably does

The test you set: if this column holds only a different interface, or a bundle of other people's features, we should rethink.

| # | Capability | Evidence that no listed project shows it | Is it a real capability, or interface/bundling? |
|---|---|---|---|
| 1 | **A behavioural oracle declared by the developer, applied to any implementation.** The contract states the expected read output, state changes, value ranges and errors, and the same tests check a generated driver, a hand-written driver, or one built by any tool | resfuzz has no expected-value oracle, only crash, hang and deadline. resmgr-kit's spec-derived tests are documented only for its own generated server. qshim appears to test the clients of a driver | **Real.** It is the oracle itself, not the interface |
| 2 | **Detecting silent wrong behaviour**: a driver that *keeps running* but accepts an out-of-range value, returns the wrong `errno`, or reports the wrong state | A crash/hang/deadline oracle (resfuzz) cannot see these by design: the driver replies quickly and does not crash. Our planted bugs `BUG_RANGE` and `BUG_ERRNO` are exactly this class | **Real.** This is the clearest gap, and it follows from #1 |
| 3 | **Implementation-independent evidence**: one test binary, identified by its SHA-256, checks two independently written drivers, so their results can be compared like for like | Not shown by any listed project | **Real but modest.** It is the natural consequence of #1, made visible |
| 4 | **Traceable verdicts**: every check names the contract term and YAML line it verifies, and a coverage map lists promises verified, failed and *not verifiable* | Not shown by any listed project | **Partly real.** Traceability is a genuine property of a conformance tool, but on its own it would count as reporting polish |
| 5 | **Robustness promises with expected outcomes**, not only "didn't crash": for example *"a short payload must return `EINVAL` and leave the state unchanged"*, plus concurrent-client correctness | resfuzz sends malformed input but only checks for crashes and hangs. No project checks concurrent clients for *correct answers* | **Real but narrow.** It overlaps resfuzz on inputs, but differs on the oracle |
| 6 | Generator, dashboard, live timeline, crash diagnosis | resmgr-kit generates, resfuzz diagnoses crashes | **Interface or bundling.** Not a differentiator on its own |

### Verdict

**Column 4 holds a real capability: rows 1, 2 and 5.** ResMgr Studio is a **specification-derived conformance checker for QNX resource managers**. Its oracle is the developer's own contract, so it catches **drivers that run but behave wrongly**. Of the tools we found, fuzzers cannot see that class of bug, and the generator only checks the code it wrote itself.

We should present it as one sentence that each judge can check against the demo:

> **"resfuzz finds drivers that crash. ResMgr Studio finds drivers that run, but break their promises, whether we generated them or you wrote them."**

The generator stays, but as the *reference implementation* of a contract, not as the headline.

---

## 3. Honest weaknesses a judge could raise

| Weakness | Our answer |
|---|---|
| resmgr-kit already derives tests from a spec | For its own generated code. We check *any* implementation against the contract, and demonstrate it with an independently written driver and planted bugs. If resmgr-kit can also point its tests at a foreign driver, it does not document or demonstrate it |
| Our contract language only describes **simple state devices**: text `read`, value `write`, and `get`/`set`/`action` devctls. Real drivers (storage, serial, network) do not fit | True. This is version 1, and we will say so. The approach (a declared oracle plus implementation-independent tests) generalises. The language is the part that grows |
| Planted bugs are contrived | They are deliberately deterministic so the demo is reproducible. Two of the three, an off-by-one range and a wrong `errno`, are among the most common real mistakes in hand-written handlers, and a crash-only oracle cannot see them |
| "Combined features" | Rows 1, 2 and 5 are not a combination of other projects' features. No listed project has a developer-declared expected-behaviour oracle for arbitrary resource managers |

---

## 4. Additions that would strengthen the distinct capability

These are cheap, and each makes rows 1–3 more convincing:

1. **Regression certificate.** `resmgr check` writes a certificate tying together the hashes of the contract, test client and driver, the QNX version and the verdict. `--junit` produces output for CI, so a contract becomes a regression gate on every commit.
2. **Show a silent bug that a crash-oracle cannot see,** side by side: with `BUG_RANGE` the driver is alive and fast, so a crash/hang/deadline oracle reports nothing, while the contract check fails with *expected EINVAL, got EOK*.
3. **Same contract, two implementations, one test-client hash,** shown in the report and on the dashboard's compare view.

---

## 5. What this means for the plan

- Keep spec revision 2. Its core (§4, §6, §9) is exactly the capability in rows 1, 2 and 5.
- Make the pitch, README and demo lead with "promises, not just crashes".
- Add the regression certificate and `--junit` to Step 12. This is about an hour of work.
- Treat the dashboard (Step 13) as presentation of this capability, not as the differentiator.
