/*
 * thermo_driver.c: a hand-written resource manager for the thermo contract.
 *
 * This driver was written by hand, not generated. It implements the contract
 * in examples/thermo.yaml in its own way, so that `resmgr check` can show the
 * contract checks a driver ResMgr Studio did not write:
 *
 *   - the device is one struct, and the devctl() commands are a lookup table;
 *   - write() text is parsed with strtol() and an explicit end-pointer check;
 *   - write() data is copied in with resmgr_msgread();
 *   - from the contract it uses only thermo_devctl.h (command codes, payload
 *     types and the allowed ranges).
 *
 * Build and check it on QNX:
 *
 *   resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c
 *
 * Planted bugs, for demonstrations. Each is off unless its flag is given:
 *
 *   -DBUG_RANGE        write() accepts 126, one above the promised maximum
 *   -DBUG_ERRNO        SET_THRESHOLD rejects out-of-range values with ERANGE, not EINVAL
 *   -DBUG_SHORT_CRASH  SET_THRESHOLD forgets the payload-size check and crashes on a short payload
 *   -DBUG_HANG         GET_THRESHOLD never replies
 *
 *   resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c --cflags "-DBUG_RANGE"
 */

#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <sys/iofunc.h>
#include <sys/dispatch.h>

#include "thermo_devctl.h"

#define MAX_WRITE 256

#ifdef BUG_RANGE
#define TEMPERATURE_UPPER 126 /* planted bug: off by one */
#else
#define TEMPERATURE_UPPER THERMO_TEMPERATURE_MAX
#endif

#ifdef BUG_ERRNO
#define OUT_OF_RANGE ERANGE /* planted bug: the contract promises EINVAL */
#else
#define OUT_OF_RANGE EINVAL
#endif

struct thermo {
    int32_t temperature;
    int32_t threshold;
    char text[16]; /* what read() returns: the temperature and a newline */
    size_t text_len;
};

static struct thermo dev = { .temperature = 22, .threshold = 30 };

static void refresh_text(void)
{
    dev.text_len = (size_t)snprintf(dev.text, sizeof dev.text, "%d\n", (int)dev.temperature);
}

/* ---- read() ------------------------------------------------------------ */

static int thermo_read(resmgr_context_t *ctp, io_read_t *msg, iofunc_ocb_t *ocb)
{
    int err = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (err != EOK) {
        return err;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    off_t at = ocb->offset;
    size_t n = 0;
    if (at >= 0 && (size_t)at < dev.text_len) {
        n = dev.text_len - (size_t)at;
        if (n > _IO_READ_GET_NBYTES(msg)) {
            n = _IO_READ_GET_NBYTES(msg);
        }
    }
    _IO_SET_READ_NBYTES(ctp, n);
    if (n == 0) {
        return _RESMGR_NPARTS(0);
    }
    ocb->offset += n;
    return _RESMGR_PTR(ctp, dev.text + at, n);
}

/* ---- write() ----------------------------------------------------------- */

/* Accept one whole number, optionally followed by a newline. */
static int parse_temperature(const char *s, int32_t *out)
{
    char *end;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (end == s || errno == ERANGE) {
        return EINVAL;
    }
    if (*end == '\n') {
        end++;
    }
    if (*end != '\0') {
        return EINVAL;
    }
    if (v < THERMO_TEMPERATURE_MIN || v > TEMPERATURE_UPPER) {
        return EINVAL;
    }
    *out = (int32_t)v;
    return EOK;
}

static int thermo_write(resmgr_context_t *ctp, io_write_t *msg, iofunc_ocb_t *ocb)
{
    int err = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (err != EOK) {
        return err;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    size_t len = _IO_WRITE_GET_NBYTES(msg);
    if (len > MAX_WRITE) {
        return EINVAL;
    }
    char buf[MAX_WRITE + 1];
    if (resmgr_msgread(ctp, buf, len, sizeof msg->i) != (ssize_t)len) {
        return EIO;
    }
    buf[len] = '\0';

    int32_t t;
    err = parse_temperature(buf, &t);
    if (err != EOK) {
        printf("thermo: refused write\n");
        return err;
    }
    dev.temperature = t;
    refresh_text();
    printf("thermo: temperature now %d\n", (int)t);
    _IO_SET_WRITE_NBYTES(ctp, len);
    return _RESMGR_NPARTS(0);
}

/* ---- devctl(): a table of commands ------------------------------------- */

/* The incoming payload, or NULL if the client sent less than `size` bytes. */
static const void *payload(resmgr_context_t *ctp, io_devctl_t *msg, size_t size)
{
    if (msg->i.nbytes < size || (size_t)ctp->info.msglen < sizeof msg->i + size) {
        return NULL;
    }
    return _DEVCTL_DATA(msg->i);
}

static int reply_int(resmgr_context_t *ctp, io_devctl_t *msg, int32_t value)
{
    if (msg->i.nbytes < sizeof value) {
        return EINVAL;
    }
    memset(&msg->o, 0, sizeof msg->o);
    msg->o.nbytes = sizeof value;
    memcpy(_DEVCTL_DATA(msg->o), &value, sizeof value);
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o + sizeof value);
}

static int get_temperature(resmgr_context_t *ctp, io_devctl_t *msg)
{
    return reply_int(ctp, msg, dev.temperature);
}

static int get_threshold(resmgr_context_t *ctp, io_devctl_t *msg)
{
#ifdef BUG_HANG
    for (;;) {
        pause(); /* planted bug: never replies */
    }
#endif
    return reply_int(ctp, msg, dev.threshold);
}

static int set_threshold(resmgr_context_t *ctp, io_devctl_t *msg)
{
    const int32_t *in = payload(ctp, msg, sizeof *in);
#ifndef BUG_SHORT_CRASH
    if (in == NULL) {
        return EINVAL;
    }
#endif
    int32_t v = *in; /* with BUG_SHORT_CRASH, a short payload makes this a NULL dereference */
    if (v < THERMO_THRESHOLD_MIN || v > THERMO_THRESHOLD_MAX) {
        return OUT_OF_RANGE;
    }
    dev.threshold = v;
    printf("thermo: threshold now %d\n", (int)v);
    memset(&msg->o, 0, sizeof msg->o);
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o);
}

static const struct command {
    unsigned dcmd;
    int changes_state; /* needs a descriptor opened for writing */
    int (*run)(resmgr_context_t *ctp, io_devctl_t *msg);
} commands[] = {
    { THERMO_DCMD_GET_TEMPERATURE, 0, get_temperature },
    { THERMO_DCMD_SET_THRESHOLD, 1, set_threshold },
    { THERMO_DCMD_GET_THRESHOLD, 0, get_threshold },
};

static int thermo_devctl(resmgr_context_t *ctp, io_devctl_t *msg, iofunc_ocb_t *ocb)
{
    int err = iofunc_devctl_default(ctp, msg, ocb);
    if (err != _RESMGR_DEFAULT) {
        return err;
    }
    for (size_t i = 0; i < sizeof commands / sizeof commands[0]; i++) {
        const struct command *c = &commands[i];
        if (c->dcmd != (unsigned)msg->i.dcmd) {
            continue;
        }
        if (c->changes_state && !(ocb->ioflag & _IO_FLAG_WR)) {
            return EBADF;
        }
        return c->run(ctp, msg);
    }
    return ENOTTY;
}

/* ---- main -------------------------------------------------------------- */

int main(void)
{
    static resmgr_connect_funcs_t connect;
    static resmgr_io_funcs_t io;
    static iofunc_attr_t attr;
    resmgr_attr_t rattr = { .nparts_max = 1, .msg_max_size = 2048 };

    setvbuf(stdout, NULL, _IOLBF, 0);
    refresh_text();

    dispatch_t *dpp = dispatch_create();
    if (dpp == NULL) {
        perror("thermo: dispatch_create");
        return 1;
    }
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect, _RESMGR_IO_NFUNCS, &io);
    io.read = thermo_read;
    io.write = thermo_write;
    io.devctl = thermo_devctl;
    iofunc_attr_init(&attr, S_IFCHR | 0666, NULL, NULL);

    if (resmgr_attach(dpp, &rattr, THERMO_PATH, _FTYPE_ANY, 0, &connect, &io, &attr) == -1) {
        perror("thermo: resmgr_attach");
        return 1;
    }
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    printf("thermo: serving %s\n", THERMO_PATH);

    /* SIGTERM ends the process; the kernel then removes the path. */
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) {
            perror("thermo: dispatch_block");
            return 1;
        }
        dispatch_handler(ctp);
    }
}
