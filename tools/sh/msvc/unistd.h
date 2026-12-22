/* What sh3emu.c needs of POSIX, for MSVC. */
#pragma once
#include <fcntl.h>
#include <io.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>
#define __builtin_bswap32 _byteswap_ulong
#define off_t long long
#define ssize_t long long
#define fseeko _fseeki64
#define ftello _ftelli64

/* Moves the file position: one machine reads its disc from one thread. Copies share the file. */
static long long pread(int fd, void *buf, size_t n, long long at)
{
    if (_lseeki64(fd, at, 0) < 0) return -1;
    size_t got = 0;
    while (got < n) {
        int k = _read(fd, (char *)buf + got, (unsigned)(n - got));
        if (k <= 0) break;
        got += (size_t)k;
    }
    return (long long)got;
}
