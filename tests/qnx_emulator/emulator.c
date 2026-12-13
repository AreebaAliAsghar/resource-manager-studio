/*
 * Host emulator for generated resource managers (tests only).
 *
 * Runs a generated driver (compiled with -Dmain=driver_main) in a thread and
 * a generated test client (compiled with -Dmain=test_main) in the main
 * thread. The client's open/read/write/close/stat calls are redirected here
 * with the linker's --wrap option, and devctl() is provided directly. Each
 * call becomes a message that the driver thread receives through
 * dispatch_block() and handles through dispatch_handler(), much as on QNX.
 *
 * This checks the generated logic end to end on the host. It is not QNX: the
 * real proof is running on QNX 8.0 (implementation plan, step 5).
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <sys/iofunc.h>
#include <devctl.h>

enum { MSG_READ = 1, MSG_WRITE, MSG_DEVCTL };
#define MSG_BUF 4096
#define FD_BASE 1000
#define MAX_FDS 16

int driver_main(int argc, char *argv[]);
int test_main(void);

/* ---- registered resource manager ---------------------------------------- */

static const resmgr_io_funcs_t *g_io;
static iofunc_attr_t *g_attr;
static char g_path[256];
static bool g_attached;

/* ---- one in-flight message at a time ------------------------------------ */

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cond = PTHREAD_COND_INITIALIZER;
static bool g_pending, g_done;
static int g_status;
static resmgr_context_t g_ctx;
static _Alignas(16) unsigned char g_msg[MSG_BUF];

typedef struct { bool used; iofunc_ocb_t ocb; } emu_fd_t;
static emu_fd_t g_fds[MAX_FDS];

/* ---- library functions used by the driver -------------------------------- */

void iofunc_func_init(unsigned nc, resmgr_connect_funcs_t *c, unsigned ni, resmgr_io_funcs_t *io)
{
    (void)nc; (void)ni;
    memset(c, 0, sizeof *c);
    memset(io, 0, sizeof *io);
}

void iofunc_attr_init(iofunc_attr_t *attr, mode_t mode, void *dattr, void *info)
{
    (void)dattr; (void)info;
    memset(attr, 0, sizeof *attr);
    attr->mode = mode;
}

int iofunc_read_verify(resmgr_context_t *ctp, io_read_t *msg, iofunc_ocb_t *ocb, int *nb)
{
    (void)ctp; (void)msg; (void)nb;
    return (ocb->ioflag & _IO_FLAG_RD) ? EOK : EBADF;
}

int iofunc_write_verify(resmgr_context_t *ctp, io_write_t *msg, iofunc_ocb_t *ocb, int *nb)
{
    (void)ctp; (void)msg; (void)nb;
    return (ocb->ioflag & _IO_FLAG_WR) ? EOK : EBADF;
}

int iofunc_devctl_default(resmgr_context_t *ctp, io_devctl_t *msg, iofunc_ocb_t *ocb)
{
    (void)ctp; (void)msg; (void)ocb;
    return _RESMGR_DEFAULT;
}

ssize_t resmgr_msgget(resmgr_context_t *ctp, void *dst, size_t size, size_t offset)
{
    size_t avail = ctp->info.msglen > offset ? ctp->info.msglen - offset : 0;
    size_t n = size < avail ? size : avail;
    memcpy(dst, (unsigned char *)ctp->emu_msg + offset, n);
    return (ssize_t)n;
}

dispatch_t *dispatch_create_channel(int chid, unsigned flags)
{
    (void)chid; (void)flags;
    return (dispatch_t *)&g_ctx; /* any non-NULL handle */
}

int resmgr_attach(dispatch_t *dpp, resmgr_attr_t *attr, const char *path, int ftype, unsigned flags,
                  const resmgr_connect_funcs_t *connect, const resmgr_io_funcs_t *io, void *handle)
{
    (void)dpp; (void)attr; (void)ftype; (void)flags; (void)connect;
    pthread_mutex_lock(&g_lock);
    g_io = io;
    g_attr = handle;
    snprintf(g_path, sizeof g_path, "%s", path);
    pthread_mutex_unlock(&g_lock);
    return 1;
}

int resmgr_detach(dispatch_t *dpp, int id, unsigned flags)
{
    (void)dpp; (void)id; (void)flags;
    return 0;
}

dispatch_context_t *dispatch_context_alloc(dispatch_t *dpp)
{
    (void)dpp;
    return &g_ctx;
}

void dispatch_context_free(dispatch_context_t *ctp) { (void)ctp; }
int dispatch_destroy(dispatch_t *dpp) { (void)dpp; return 0; }

dispatch_context_t *dispatch_block(dispatch_context_t *ctp)
{
    pthread_mutex_lock(&g_lock);
    /* The driver has finished starting up (and logging) once it first waits
     * for a message; only then let the client start. */
    if (!g_attached) {
        g_attached = true;
        pthread_cond_broadcast(&g_cond);
    }
    while (!g_pending) {
        pthread_cond_wait(&g_cond, &g_lock);
    }
    pthread_mutex_unlock(&g_lock);
    return ctp;
}

int dispatch_handler(dispatch_context_t *ctp)
{
    int status;
    iofunc_ocb_t *ocb = ctp->emu_ocb;
    switch (ctp->emu_type) {
    case MSG_READ:   status = g_io->read(ctp, ctp->emu_msg, ocb); break;
    case MSG_WRITE:  status = g_io->write(ctp, ctp->emu_msg, ocb); break;
    case MSG_DEVCTL: status = g_io->devctl(ctp, ctp->emu_msg, ocb); break;
    default:         status = ENOSYS;
    }
    pthread_mutex_lock(&g_lock);
    g_status = status;
    g_pending = false;
    g_done = true;
    pthread_cond_broadcast(&g_cond);
    pthread_mutex_unlock(&g_lock);
    return 0;
}

/* Send the message in g_msg/g_ctx to the driver and wait for the reply. */
static int transact(int type, iofunc_ocb_t *ocb, size_t msglen)
{
    pthread_mutex_lock(&g_lock);
    memset(g_ctx.iov, 0, sizeof g_ctx.iov);
    g_ctx.emu_type = type;
    g_ctx.emu_msg = g_msg;
    g_ctx.emu_ocb = ocb;
    g_ctx.emu_nbytes = 0;
    g_ctx.offset = 0;
    g_ctx.info.msglen = msglen;
    g_ctx.info.srcmsglen = msglen;
    g_done = false;
    g_pending = true;
    pthread_cond_broadcast(&g_cond);
    while (!g_done) {
        pthread_cond_wait(&g_cond, &g_lock);
    }
    int status = g_status;
    pthread_mutex_unlock(&g_lock);
    return status;
}

/* ---- client side: wrapped system calls ----------------------------------- */

int __real_open(const char *path, int flags, ...);
ssize_t __real_read(int fd, void *buf, size_t n);
ssize_t __real_write(int fd, const void *buf, size_t n);
int __real_close(int fd);
int __real_stat(const char *path, struct stat *st);

static emu_fd_t *lookup(int fd)
{
    int i = fd - FD_BASE;
    return (i >= 0 && i < MAX_FDS && g_fds[i].used) ? &g_fds[i] : NULL;
}

int __wrap_open(const char *path, int flags, ...)
{
    if (strcmp(path, g_path) != 0) {
        va_list ap;
        va_start(ap, flags);
        int mode = va_arg(ap, int);
        va_end(ap);
        return __real_open(path, flags, mode);
    }
    for (int i = 0; i < MAX_FDS; i++) {
        if (!g_fds[i].used) {
            memset(&g_fds[i], 0, sizeof g_fds[i]);
            g_fds[i].used = true;
            g_fds[i].ocb.attr = g_attr;
            g_fds[i].ocb.ioflag = (flags & O_ACCMODE) + 1; /* as QNX: O_RDONLY+1 = _IO_FLAG_RD */
            return FD_BASE + i;
        }
    }
    errno = EMFILE;
    return -1;
}

int __wrap_close(int fd)
{
    emu_fd_t *f = lookup(fd);
    if (f == NULL) {
        return __real_close(fd);
    }
    f->used = false;
    return 0;
}

int __wrap_stat(const char *path, struct stat *st)
{
    if (strcmp(path, g_path) != 0) {
        return __real_stat(path, st);
    }
    memset(st, 0, sizeof *st);
    st->st_mode = g_attr->mode;
    return 0;
}

ssize_t __wrap_read(int fd, void *buf, size_t n)
{
    emu_fd_t *f = lookup(fd);
    if (f == NULL) {
        return __real_read(fd, buf, n);
    }
    io_read_t *msg = (io_read_t *)g_msg;
    memset(msg, 0, sizeof *msg);
    msg->i.nbytes = (uint32_t)n;
    int status = transact(MSG_READ, &f->ocb, sizeof msg->i);
    if (status > 0) {
        errno = status;
        return -1;
    }
    size_t got = g_ctx.emu_nbytes;
    if (got > 0) {
        memcpy(buf, g_ctx.iov[0].base, got < n ? got : n);
    }
    return (ssize_t)got;
}

ssize_t __wrap_write(int fd, const void *buf, size_t n)
{
    emu_fd_t *f = lookup(fd);
    if (f == NULL) {
        return __real_write(fd, buf, n);
    }
    io_write_t *msg = (io_write_t *)g_msg;
    if (sizeof msg->i + n > MSG_BUF) {
        errno = EMSGSIZE;
        return -1;
    }
    memset(msg, 0, sizeof msg->i);
    msg->i.nbytes = (uint32_t)n;
    memcpy(g_msg + sizeof msg->i, buf, n);
    int status = transact(MSG_WRITE, &f->ocb, sizeof msg->i + n);
    if (status > 0) {
        errno = status;
        return -1;
    }
    return (ssize_t)g_ctx.emu_nbytes;
}

int devctl(int fd, int dcmd, void *data, size_t nbytes, int *info)
{
    (void)info;
    emu_fd_t *f = lookup(fd);
    if (f == NULL) {
        return EBADF;
    }
    io_devctl_t *msg = (io_devctl_t *)g_msg;
    memset(g_msg, 0, MSG_BUF);
    msg->i.dcmd = (uint32_t)dcmd;
    msg->i.nbytes = (uint32_t)nbytes;
    size_t sent = 0;
    if (((unsigned)dcmd & 0x80000000u) && data != NULL) { /* DEVDIR_TO: client sends data */
        sent = nbytes;
        memcpy(g_msg + sizeof msg->i, data, nbytes);
    }
    int status = transact(MSG_DEVCTL, &f->ocb, sizeof msg->i + sent);
    if (status > 0) {
        return status;
    }
    if (status == _RESMGR_DEFAULT) {
        return ENOTTY; /* what QNX's devctl() reports for an unhandled dcmd */
    }
    if (g_ctx.iov[0].base == &msg->o && g_ctx.iov[0].len > sizeof msg->o) {
        size_t payload = g_ctx.iov[0].len - sizeof msg->o;
        if (((unsigned)dcmd & 0x40000000u) && data != NULL) { /* DEVDIR_FROM */
            memcpy(data, (unsigned char *)&msg->o + sizeof msg->o, payload < nbytes ? payload : nbytes);
        }
    }
    return g_ctx.iov[0].base == &msg->o ? msg->o.ret_val : EOK;
}

/* ---- program entry -------------------------------------------------------- */

static void *driver_thread(void *arg)
{
    (void)arg;
    char *argv[] = { "driver", NULL };
    driver_main(1, argv);
    return NULL;
}

int main(void)
{
    pthread_t t;
    pthread_create(&t, NULL, driver_thread, NULL);
    pthread_mutex_lock(&g_lock);
    while (!g_attached) {
        pthread_cond_wait(&g_cond, &g_lock);
    }
    pthread_mutex_unlock(&g_lock);
    int rc = test_main();
    fflush(stdout);
    _exit(rc); /* the driver thread is still blocked waiting for messages */
}
