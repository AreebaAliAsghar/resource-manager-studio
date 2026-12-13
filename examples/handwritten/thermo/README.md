# Hand-written thermo driver

A QNX resource manager for `/dev/thermo`, written by hand against the contract in
[`examples/thermo.yaml`](../../thermo.yaml). It shows that ResMgr Studio checks drivers it did not write.

It is deliberately different from the generated driver: the device is one struct, the `devctl()`
commands are a lookup table, `write()` text is parsed with `strtol()`, and write data is copied in
with `resmgr_msgread()`. From the contract it uses only `thermo_devctl.h`.

## Check it

```sh
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c
```

Or build it with its own Makefile (the directory form):

```sh
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo
```

## Planted bugs

Each bug is off unless you switch it on with a compiler flag, so the clean driver is never changed:

| Flag | The mistake | Caught by |
|---|---|---|
| `-DBUG_RANGE` | `write()` accepts 126, one above the promised maximum of 125 | `write_above_max` |
| `-DBUG_ERRNO` | `SET_THRESHOLD` rejects out-of-range values with `ERANGE` instead of `EINVAL` | `devctl_set_SET_THRESHOLD_below_min` and `_above_max` |
| `-DBUG_SHORT_CRASH` | `SET_THRESHOLD` forgets the payload-size check and crashes on a short payload | `robust_short_SET_THRESHOLD`; the checks after it are skipped |
| `-DBUG_HANG` | `GET_THRESHOLD` never replies | the watchdog, after 20 s |

```sh
resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c --cflags "-DBUG_RANGE"
```
