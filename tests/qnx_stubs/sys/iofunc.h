/* Host-side stub of <sys/iofunc.h>; see ../README.md. */
#ifndef STUB_IOFUNC_H
#define STUB_IOFUNC_H
#include <stdint.h>
#include <sys/types.h>
#include <sys/stat.h>

#define EOK 0

typedef struct _iofunc_attr { unsigned flags; mode_t mode; off_t nbytes; } iofunc_attr_t;
typedef struct _iofunc_ocb { iofunc_attr_t *attr; int ioflag; off_t offset; } iofunc_ocb_t;

#define IOFUNC_ATTR_ATIME 0x0002u
#define IOFUNC_ATTR_MTIME 0x0004u
#define IOFUNC_ATTR_CTIME 0x0008u
#define _IO_FLAG_RD 0x01
#define _IO_FLAG_WR 0x02

#ifndef RESMGR_OCB_T
#define RESMGR_OCB_T iofunc_ocb_t
#endif

#include <sys/dispatch.h>

int iofunc_read_verify(resmgr_context_t *ctp, io_read_t *msg, iofunc_ocb_t *ocb, int *nonblock);
int iofunc_write_verify(resmgr_context_t *ctp, io_write_t *msg, iofunc_ocb_t *ocb, int *nonblock);
int iofunc_devctl_default(resmgr_context_t *ctp, io_devctl_t *msg, iofunc_ocb_t *ocb);
void iofunc_func_init(unsigned nconnect, resmgr_connect_funcs_t *connect, unsigned nio, resmgr_io_funcs_t *io);
void iofunc_attr_init(iofunc_attr_t *attr, mode_t mode, void *dattr, void *info);
#endif
