/* Host-side stub of <devctl.h>; see README.md. */
#ifndef STUB_DEVCTL_H
#define STUB_DEVCTL_H
#include <stddef.h>
#define _DCMD_MISC 0x0500
#define __DIOF(class, cmd, data) ((sizeof(data) << 16) + (class) + (cmd) + 0x40000000)
#define __DIOT(class, cmd, data) ((sizeof(data) << 16) + (class) + (cmd) + 0x80000000)
#define __DION(class, cmd) ((class) + (cmd))
int devctl(int fd, int dcmd, void *data, size_t nbytes, int *info);
#endif
