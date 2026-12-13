/* Host-side stub of <sys/dispatch.h> (and parts of <sys/resmgr.h>); see ../README.md. */
#ifndef STUB_DISPATCH_H
#define STUB_DISPATCH_H
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#ifndef RESMGR_OCB_T
#define RESMGR_OCB_T void
#endif

typedef struct { void *base; size_t len; } iov_t;
#define SETIOV(iov, b, n) ((iov)->base = (void *)(b), (iov)->len = (n))

struct _msg_info { size_t msglen; size_t srcmsglen; };
typedef struct _resmgr_context {
    int rcvid;
    struct _msg_info info;
    size_t offset;
    iov_t iov[1];
    /* Fields used only by the host emulator (tests/qnx_emulator). */
    int emu_type;
    void *emu_msg;
    void *emu_ocb;
    size_t emu_nbytes;
} resmgr_context_t;
typedef struct _dispatch dispatch_t;
typedef resmgr_context_t dispatch_context_t;
typedef struct { unsigned nparts_max; unsigned msg_max_size; } resmgr_attr_t;

#define _IO_XTYPE_MASK 0xffu
#define _IO_XTYPE_NONE 0x00u

typedef union { struct { uint16_t type; uint32_t xtype; uint32_t nbytes; } i; } io_read_t;
typedef union { struct { uint16_t type; uint32_t xtype; uint32_t nbytes; } i; } io_write_t;
typedef union {
    struct { uint16_t type; uint32_t dcmd; uint32_t nbytes; } i;
    struct { int32_t ret_val; uint32_t nbytes; } o;
} io_devctl_t;

#define _IO_READ_GET_NBYTES(msg) ((msg)->i.nbytes)
#define _IO_WRITE_GET_NBYTES(msg) ((msg)->i.nbytes)
#define _IO_SET_READ_NBYTES(ctp, n) ((ctp)->emu_nbytes = (n))
#define _IO_SET_WRITE_NBYTES(ctp, n) ((ctp)->emu_nbytes = (n))
#define _IO_INPUT_PAYLOAD(msg) ((void *)((char *)&(msg)->i + sizeof((msg)->i)))
#define _IO_OUTPUT_PAYLOAD(msg) ((void *)((char *)&(msg)->o + sizeof((msg)->o)))

#define _RESMGR_DEFAULT (-1)
#define _RESMGR_NPARTS(n) (-((n) + 2))
#define _RESMGR_PTR(ctp, p, n) ((ctp)->iov[0].base = (void *)(p), (ctp)->iov[0].len = (n), _RESMGR_NPARTS(1))
#define _FTYPE_ANY 0
#define _RESMGR_DETACH_ALL 0
#define _RESMGR_CONNECT_NFUNCS 10
#define _RESMGR_IO_NFUNCS 30
#define DISPATCH_FLAG_NOLOCK 0x01

typedef struct { unsigned nfuncs; } resmgr_connect_funcs_t;
typedef struct {
    unsigned nfuncs;
    int (*read)(resmgr_context_t *, io_read_t *, RESMGR_OCB_T *);
    int (*write)(resmgr_context_t *, io_write_t *, RESMGR_OCB_T *);
    int (*devctl)(resmgr_context_t *, io_devctl_t *, RESMGR_OCB_T *);
} resmgr_io_funcs_t;

ssize_t resmgr_msgget(resmgr_context_t *ctp, void *msg, size_t size, size_t offset);
dispatch_t *dispatch_create_channel(int chid, unsigned flags);
int resmgr_attach(dispatch_t *dpp, resmgr_attr_t *attr, const char *path, int ftype, unsigned flags,
                  const resmgr_connect_funcs_t *connect, const resmgr_io_funcs_t *io, void *handle);
int resmgr_detach(dispatch_t *dpp, int id, unsigned flags);
dispatch_context_t *dispatch_context_alloc(dispatch_t *dpp);
void dispatch_context_free(dispatch_context_t *ctp);
dispatch_context_t *dispatch_block(dispatch_context_t *ctp);
int dispatch_handler(dispatch_context_t *ctp);
int dispatch_destroy(dispatch_t *dpp);
#endif
