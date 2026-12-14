# Write a QNX resource manager and check it against a contract

In this tutorial you will:

1. learn what a QNX resource manager is and why QNX is built around them,
2. write a behavioural contract for a simulated temperature sensor, `/dev/thermo`,
3. generate a resource manager from it and read the important parts of the C code,
4. build it with `qcc`, run it on QNX 8.0, and use it from the QNX shell,
5. verify it automatically on QNX and read the report,
6. check a hand-written driver against the same contract,
7. break a driver on purpose, watch the contract catch it, read the violation, and fix it.

**Time:** about 30 minutes, once the QNX target is set up.
**You need:** Python 3.12, QNX SDP 8.0 and the QNX VM from [`qnx-environment-setup.md`](qnx-environment-setup.md). Setting those up takes about an hour the first time, mostly the SDP download. For the dashboard section you also need Node.js 22.

Every command and every output below was copied from a real run on QNX 8.0.0 x86_64.

---

## 0. Set up

Clone the repository, install ResMgr Studio, load the QNX environment and start the VM:

```bash
git clone https://github.com/AreebaAliAsghar/resource-manager-studio.git
cd resource-manager-studio
python3 -m venv .venv && source .venv/bin/activate
pip install .

source ~/qnx800/qnxsdp-env.sh       # puts qcc on your PATH
scripts/qnx-vm/start-vm.sh          # boots QNX 8.0 in QEMU, about 15 s
resmgr target check
```

```
✓ Connected to resmgr-vm at root@127.0.0.1:2222: QNX 8.0.0 on x86_64, 160 ms round trip
  Settings: built-in defaults (no target.yaml)
```

If `target check` fails, it says what's wrong and what to do next, for example *start the VM* or *source qnxsdp-env.sh*.

---

## 1. What a resource manager is

QNX is a microkernel. The kernel itself does very little: it schedules threads, passes messages and handles interrupts. Almost everything else is an ordinary process. That includes the file systems, the network stack and the drivers. When such a process takes ownership of a path, it is called a **resource manager**.

```mermaid
sequenceDiagram
    participant App as Client program
    participant K as QNX microkernel
    participant RM as Resource manager<br/>(owns /dev/thermo)
    RM->>K: resmgr_attach("/dev/thermo")
    App->>K: open("/dev/thermo")
    K->>RM: _IO_CONNECT message
    RM-->>App: reply: a file descriptor
    App->>K: read(fd, buf, 64)
    K->>RM: _IO_READ message
    RM-->>App: reply: "22\n"
    App->>K: devctl(fd, GET_TEMPERATURE, ...)
    K->>RM: _IO_DEVCTL message
    RM-->>App: reply: 22
```

When a program calls `open()`, `read()`, `write()` or `devctl()` on `/dev/thermo`, the C library turns the call into a **message**. The kernel delivers the message to the resource manager, and the program waits until the resource manager replies. A driver crash can't take the kernel down with it, and drivers can be started, stopped and restarted like any other program.

That freedom comes with responsibility. The resource manager decides what every reply contains, including the error codes. Most of the hard bugs in resource managers aren't crashes. They're wrong replies:
- a range check that is off by one
- `ERANGE` returned where `EINVAL` was promised
- a `devctl` handler that trusts the client's payload size

This tutorial is about catching those.

---

## 2. Write the contract

A contract says what the device promises. Make a folder for your work and create `my-thermo/thermo.yaml`, starting with the basics:

```yaml
name: thermo
description: Simulated temperature sensor with an adjustable alert threshold.
path: /dev/thermo
permissions: "0666"

state:
  - name: temperature
    type: int32
    initial: 22

read:
  format: "{temperature}\n"
```

- `path` is where the device appears. `permissions` is its mode.
- `state` is what the device remembers: a field called `temperature` that starts at 22.
- `read.format` is what `cat /dev/thermo` prints.

Check it:

```bash
resmgr validate my-thermo/thermo.yaml
```

```
✓ my-thermo/thermo.yaml  thermo → /dev/thermo · 1 state field · 0 commands · read-only
```

### Add writes, commands and ranges

A real sensor has a **range**. This one is rated from −40 °C to 125 °C, so the contract says so. Add a second field, `threshold`, and three `devctl` commands. **Replace** the `state:` section with this one, and add `write:` and `commands:` below `read:`:

```yaml
state:
  - name: temperature
    type: int32
    initial: 22
    min: -40
    max: 125
  - name: threshold
    type: int32
    initial: 200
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
```

- `write.target` means `echo 30 > /dev/thermo` sets the temperature.
- A `get` command returns a field. A `set` command changes one. An `action` command sets a field to a fixed value; see `examples/doorlock.yaml` for one.
- `min` and `max` are promises. A value outside the range must be **rejected with `EINVAL`, and the state must not change**.

There is a deliberate mistake in that snippet. Validate it:

```
✗ my-thermo/thermo.yaml — 1 problem
    state[1].initial: 200 is above this field's max (125)
```

The contract can't break its own promise, so the threshold can't start at 200. Change `initial: 200` to `initial: 30`, and validation passes.

Mistakes in names are caught as well. A typo such as `kind: sett` gives:

```
    commands[1].kind: 'sett' is not a command kind. Did you mean 'set'? Use get, set or action.
```

### Add robustness promises

Finally, say how the driver must handle **bad requests**. Add this at the end of the file:

```yaml
robustness:
  concurrent_clients: 8
```

You only wrote one line, but the `robustness` section brings five promises, all on by default:

| Promise | What the driver must do |
|---|---|
| `oversized_write: true` | A `write()` of more than 256 bytes fails with `EINVAL` |
| `short_payloads: true` | A `devctl` whose payload is one byte too small fails with `EINVAL`, and the state doesn't change |
| `unknown_commands: 3` | Three made-up `devctl` codes each fail with `ENOTTY`, QNX's error for an unsupported command |
| `write_access: true` | `SET_THRESHOLD` on a descriptor opened read-only fails with `EBADF` |
| `concurrent_clients: 8` | 8 client processes reading at the same time all get correct answers (the default is 4) |

```
✓ my-thermo/thermo.yaml  thermo → /dev/thermo · 2 state fields · 3 commands · writes → temperature
```

Your contract now matches [`examples/thermo.yaml`](../examples/thermo.yaml).

---

## 3. Generate a driver and read it

```bash
resmgr generate my-thermo/thermo.yaml -o build
```

```
✓ Generated thermo → build/thermo/
    Makefile                       33 lines
    README.md                      71 lines
    spec.yaml                      36 lines
    src/thermo_devctl.h            37 lines
    src/thermo_resmgr.c           431 lines
    test/thermo_test.c            834 lines
```

That's six files:
- `thermo_resmgr.c` is the driver.
- `thermo_test.c` is the contract turned into a test client.
- `thermo_devctl.h` is the **contract header**. Both of them include it.

### The contract header

```c
#define THERMO_PATH "/dev/thermo"

/* Allowed ranges, inclusive. A write() or set command outside them fails with EINVAL. */
#define THERMO_TEMPERATURE_MIN (-40)
#define THERMO_TEMPERATURE_MAX 125

#define THERMO_DCMD_GET_TEMPERATURE __DIOF(_DCMD_MISC, 0x01, int32_t)  /* get temperature */
#define THERMO_DCMD_SET_THRESHOLD __DIOT(_DCMD_MISC, 0x02, int32_t)  /* set threshold */
#define THERMO_DCMD_GET_THRESHOLD __DIOF(_DCMD_MISC, 0x03, int32_t)  /* get threshold */
```

A QNX `devctl` command code holds the direction and size of its payload:
- `__DIOF` means data comes **f**rom the device.
- `__DIOT` means data goes **t**o the device.
- `__DION` means no data.

Because the driver and every client share this header, they agree on command codes and payload sizes.

### Registering the path

The end of `main()` is the core of every resource manager:

```c
/* 2. Start from the standard POSIX behaviour (open, close, stat, lseek,
 *    permissions...) and override only read, write and devctl. */
iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
io_funcs.read = io_read;
io_funcs.write = io_write;
io_funcs.devctl = io_devctl;

/* 4. Register the path. From here on, clients can open /dev/thermo. */
int id = resmgr_attach(dpp, &rattr, THERMO_PATH, _FTYPE_ANY, 0,
                       &connect_funcs, &io_funcs, &attr);

/* 5. The message loop: wait for a request, then let the library route it
 *    to the right handler and send the reply. */
while (!stop_requested) {
    if (dispatch_block(ctp) == NULL) { ... }
    dispatch_handler(ctp);
}
```

The `iofunc` library already knows how to handle `open`, `close`, `stat`, permissions and the rest. You only write the handlers that make your device different.

### `io_read`: honour the offset

```c
/* Serve the part of the text the client has not read yet. Returning zero
 * bytes once the offset reaches the end is what lets `cat` finish. */
size_t nbytes = 0;
if (ocb->offset >= 0 && (uint64_t)ocb->offset < total) {
    size_t left = total - (size_t)ocb->offset;
    size_t wanted = _IO_READ_GET_NBYTES(msg);
    nbytes = wanted < left ? wanted : left;
}
...
SETIOV(ctp->iov, read_buffer + ocb->offset, nbytes);
_IO_SET_READ_NBYTES(ctp, nbytes);
ocb->offset += nbytes;
return _RESMGR_NPARTS(1);
```

Each open file has its own **OCB** (open control block), which holds that client's offset. If a driver forgets to move the offset forward, `cat` never sees the end of the file and loops forever. The contract's `read_eof` check catches that.

### `io_devctl`: check everything the client sends

```c
case THERMO_DCMD_SET_THRESHOLD: {
    if ((ocb->ioflag & _IO_FLAG_WR) == 0) {
        return EBADF; /* changing state requires opening the device for writing */
    }
    int32_t value;
    if (!input_ok(ctp, msg, sizeof value)) {
        return EINVAL;
    }
    memcpy(&value, _IO_INPUT_PAYLOAD(msg), sizeof value);
    if (value < THERMO_THRESHOLD_MIN || value > THERMO_THRESHOLD_MAX) {
        return EINVAL;
    }
    state.threshold = value;
    return reply_with(ctp, msg, NULL, 0);
}
...
default:
    return ENOTTY; /* QNX's documented error for an unsupported dcmd */
```

Each line keeps a promise from the contract:
- The open mode is checked first (`write_access`).
- Then the payload size: `input_ok` confirms the client sent enough bytes and that they arrived (`short_payloads`).
- Then the range (`min`/`max`).
- Unknown codes get `ENOTTY` (`unknown_commands`).

---

## 4. Build it and use it on QNX

Build with the QNX compiler:

```bash
cd build/thermo && make && cd ../..
```

```
mkdir -p bin
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -o bin/thermo_resmgr src/thermo_resmgr.c -Vgcc_ntox86_64
qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -Isrc -o bin/thermo_test test/thermo_test.c -Vgcc_ntox86_64
```

Copy both programs to QNX and log in. The VM is rebuilt from scratch whenever you run `build-image.sh`, so its host key changes. These options skip the host-key check for this local VM only:

```bash
QNX="-i $HOME/.ssh/qnx_vm -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
scp $QNX -P 2222 build/thermo/bin/* root@127.0.0.1:/tmp/
ssh $QNX -p 2222 root@127.0.0.1
```

Now you're in the QNX shell. Start the driver in the background and use it like a file:

```sh
cd /tmp
./thermo_resmgr &
```
```
[thermo] ready on /dev/thermo (pid 8396821)
[thermo] initial -> 22
```
```sh
ls -l /dev/thermo
```
```
crw-rw-rw-  1 root root 0,   1 2026-12-14 13:20 /dev/thermo
```
```sh
cat /dev/thermo
```
```
22
```
```sh
echo 30 > /dev/thermo
cat /dev/thermo
```
```
[thermo] write -> 30
30
```
```sh
echo 500 > /dev/thermo        # outside the contract's range
cat /dev/thermo
```
```
[thermo] rejected write: "500" is not a valid temperature
30
```

The write of 500 failed, with exit status 1, and the temperature stayed at 30, just as the contract promises. Now look at the driver with `pidin`:

```sh
pidin -p thermo_resmgr
```
```
     pid tid name                         prio STATE          Blocked
 8396821   1 ./thermo_resmgr               10r RECEIVE        1
```

**RECEIVE** means the driver is blocked in the kernel, waiting for the next message. An idle resource manager uses no CPU at all.

Stop it, and the path disappears with it:

```sh
slay thermo_resmgr
ls /dev/thermo
```
```
[thermo] stopped
ls: /dev/thermo: No such file or directory
```

Type `exit` to leave the QNX shell.

---

## 5. Verify it automatically

Poking at the device by hand doesn't scale. `resmgr run` does every step for you:
1. validate
2. generate
3. build with `qcc`
4. copy to QNX
5. start the driver
6. run the test client **on QNX**
7. stop the driver
8. report

```bash
resmgr run my-thermo/thermo.yaml
```

```
  ✓ validate  thermo → /dev/thermo                                 2 ms
  ✓ generate  6 files in build/thermo                              55 ms
  ✓ build     up to date                                           2 ms
  ✓ deploy    to root@127.0.0.1:2222:/tmp/resmgr-studio/thermo     565 ms
  ✓ start     /dev/thermo is up (pid 8724503)                      252 ms
      ✓ path_exists
      ✓ open_rdwr
      ✓ read_initial
      ✓ read_eof
      ✓ write_valid_1
      ...
      ✓ write_above_max
      ✓ devctl_set_SET_THRESHOLD_below_min
      ✓ devctl_set_SET_THRESHOLD_above_max
      ✓ robust_oversized_write
      ✓ robust_short_SET_THRESHOLD
      ✓ robust_unknown_1
      ✓ robust_readonly_SET_THRESHOLD
      ✓ robust_concurrent
  ✓ test      24/24 checks passed                                  163 ms
  ✓ stop      stopped; /dev/thermo removed                         386 ms
  ✓ report    build/thermo/report.json                             2 ms

PASS thermo: 24/24 checks passed on QNX 8.0.0 in 1.4 s
  Contract: 16 promises — 16 verified
Report: build/thermo/report.json
Certificate: build/thermo/certificate.json
```

The build says *up to date* because you already built it in step 4; on a fresh project it compiles both programs with `qcc` in under a second. Each check comes straight from the contract. For example, `write_above_max` writes 126, which is one above `max: 125`. It expects `EINVAL`, then reads the state back to make sure it didn't change.

### Read the report

The test client prints one JSON line per check. They're collected under `tests.checks` in `build/thermo/report.json`:

```json
{"check": "write_above_max", "status": "pass", "expected": "EINVAL; 125", "actual": "EINVAL; 125",
 "detail": "", "ms": 0.095, "group": "range", "contract": "state[0].max", "contract_line": 11}
```

- `contract` names the promise and `contract_line` gives its line in your YAML.
- `expected` and `actual` show the error code and the state afterwards.

The report also holds a **coverage map**. It lists all 16 promises the contract makes, and each one is verified, broken, not reached or not verifiable.

`certificate.json` records exactly what was tested:
- the SHA-256 of the contract
- the SHA-256 of the driver's sources
- the SHA-256 of the test client's source and binary
- the QNX version
- the verdict

The exit code is 0 for a pass and 1 for a failure, so the command can go straight into CI.

---

## 6. Check a driver you wrote yourself

The contract isn't tied to the generated code. Any implementation can be checked against it.

To write your own driver, ask for the contract header and a plain-language description of every promise:

```bash
resmgr contract my-thermo/thermo.yaml
```

```
✓ Contract for thermo → build/thermo-contract/
    thermo_devctl.h
    CONTRACT.md
  Write your driver with #include "thermo_devctl.h", then check it:
    resmgr check my-thermo/thermo.yaml --driver my_driver.c
```

The repository already has one: [`examples/handwritten/thermo/thermo_driver.c`](../examples/handwritten/thermo/thermo_driver.c). It was written independently and is organised differently from the generated driver:
- the device is a single struct
- the `devctl` commands are a lookup table
- writes are parsed with `strtol()`

From ResMgr Studio, it uses only `thermo_devctl.h`.

Check it:

```bash
resmgr check my-thermo/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c
```

```
  ✓ validate  thermo → /dev/thermo                                 2 ms
  ✓ generate  contract header and test client in build/thermo-check 68 ms
  ✓ build     built your driver with qcc, and the test client      311 ms
  ...
  ✓ test      24/24 checks passed                                  167 ms
  ✓ stop      stopped; /dev/thermo removed                         424 ms

PASS thermo (your driver): 24/24 checks passed on QNX 8.0.0 in 1.8 s
  Contract: 16 promises — 16 verified
```

These are the **same 24 checks**, from the **same test client binary**. Compare `test_client.binary_sha256` in `build/thermo/certificate.json` and `build/thermo-check/certificate.json`: the values are identical.

For CI, add `--junit build/thermo-junit.xml` to get the checks as JUnit XML.

---

## 7. Break it, catch it, fix it

Now make the most common mistake in a range check: an off-by-one. Copy the hand-written driver so you can edit it:

```bash
mkdir -p my-driver
cp examples/handwritten/thermo/thermo_driver.c my-driver/
```

Open `my-driver/thermo_driver.c` and find the upper limit for writes, around line 46:

```c
#define TEMPERATURE_UPPER THERMO_TEMPERATURE_MAX
```

Change it to something that looks harmless:

```c
#define TEMPERATURE_UPPER (THERMO_TEMPERATURE_MAX + 1)
```

The driver still compiles, starts and answers every request quickly. Check it:

```bash
resmgr check my-thermo/thermo.yaml --driver my-driver/thermo_driver.c
```

```
      ✓ write_below_min
      ✗ write_above_max: expected 'EINVAL; 125', got 'EOK; 126'
          returned EOK instead of EINVAL; state after the command does not match
          contract: state[0].max (my-thermo/thermo.yaml:11)
      ✓ devctl_set_SET_THRESHOLD_below_min
      ...
  ✗ test      1 of 24 checks failed

FAIL thermo (your driver): 1 of 24 checks did not pass on QNX 8.0.0 (1.7 s)
  Contract: 16 promises — 15 verified, 1 broken
Driver log:
  thermo: temperature now 125
  thermo: refused write
  thermo: temperature now 126
  ...
```

Read the violation from top to bottom:

| Part | What it tells you |
|---|---|
| `write_above_max` | The failing check: a write one step above the maximum |
| `expected 'EINVAL; 125'` | The contract says this write fails with `EINVAL` and the temperature stays at 125 |
| `got 'EOK; 126'` | The driver accepted the write and stored 126 |
| `contract: state[0].max (…:11)` | The promise it broke: `max: 125`, on line 11 of your contract |
| Driver log | `temperature now 126`: the driver agrees it stored a value it promised to refuse |

The driver never crashed or slowed down. A crash detector or a fuzzer would have reported nothing. It's the contract that knows 126 is wrong.

**Fix it.** Put the line back to `#define TEMPERATURE_UPPER THERMO_TEMPERATURE_MAX` and check again:

```
PASS thermo (your driver): 24/24 checks passed on QNX 8.0.0 in 1.8 s
```

### More planted bugs

The reference driver has four bugs you can switch on with a compiler flag, without editing any code:

```bash
resmgr check my-thermo/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c --cflags "-DBUG_ERRNO"
```

| Flag | The mistake | What the check reports |
|---|---|---|
| `-DBUG_RANGE` | `write()` accepts 126 | `write_above_max`: expected `EINVAL; 125`, got `EOK; 126` |
| `-DBUG_ERRNO` | `SET_THRESHOLD` returns `ERANGE` instead of `EINVAL` | Two range checks fail: `got 'ERANGE; 125'` |
| `-DBUG_SHORT_CRASH` | `SET_THRESHOLD` skips the payload-size check | `robust_short_SET_THRESHOLD`: *the driver crashed with SIGSEGV (memory fault) while handling this request*. The 6 later checks are skipped and say why |
| `-DBUG_HANG` | `GET_THRESHOLD` never replies | *The driver stopped answering after 'devctl_get_GET_TEMPERATURE': the test client got no reply for 20 s and was stopped.* |

The hang is the interesting one on QNX. A client blocked in `devctl()` is waiting for a reply from the server, so killing the client alone doesn't free it. The watchdog stops the test client and then the driver, so the run still finishes, reports the last check that worked and leaves the target clean.

---

## 8. The same thing in the dashboard

Build the dashboard once, then serve it:

```bash
(cd dashboard && npm ci && npm run build)
resmgr serve
```

Open <http://localhost:8000>.

- **Generated mode.** Edit the contract on the left, as a form or as YAML. The generated C updates as you type. **Run on QNX** streams every stage and check live. The **Coverage** tab lists every promise.

  ![Generated driver passing on QNX 8.0](images/dashboard-generated-pass.png)

- **My driver mode.** Switch the middle column to **My driver** and load the reference driver, or open your own `.c` file. The **fault lab** turns the planted bugs on and off. Click **Check my driver on QNX**.

  ![A violation card linked to the contract line it broke](images/dashboard-violation.png)

  Each violation card shows:
  - the promise
  - the contract line
  - the expected and actual result
  - whether the driver kept running

  Click the contract line, and the editor jumps to it and highlights it.

- **Compare.** After a generated run and a hand-written run, the **Compare** tab puts them side by side. It confirms they used the same test client binary.

  ![Generated and hand-written drivers compared](images/dashboard-compare.png)

---

## What you learned

- A QNX resource manager is a process that owns a path and answers messages. `open`, `read`, `write` and `devctl` all become messages to it.
- `iofunc` gives you POSIX behaviour for free. Your job is `io_read` (honour the offset), `io_write` and `io_devctl` (check the size, the open mode and the range, and return the right `errno`).
- A contract makes "the right `errno`" explicit and checkable. The same checks apply to any implementation, on real QNX.
- The bugs that matter most are often silent. The driver keeps running and answers quickly, but its answer is wrong.

## Next steps

- Try `examples/doorlock.yaml`, which uses an `enum` and `action` commands, and `examples/led.yaml`.
- Start a new contract with `resmgr init mydevice --template blank`.
- Add `resmgr check … --junit results.xml` to your CI, so every commit is checked against the contract.
- Read [`architecture.md`](architecture.md) to see how the pieces fit together.
