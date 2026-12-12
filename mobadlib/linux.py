"""Low-level Linux helpers: ioctl numbers, libc ioctl wrapper, kernel uevent socket."""
import ctypes
import ctypes.util
import os
import socket

_IOC_NONE, _IOC_WRITE, _IOC_READ = 0, 1, 2


def _IOC(direction, typ, nr, size):
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


def IO(typ, nr):
    return _IOC(_IOC_NONE, typ, nr, 0)


def IOR(typ, nr, size):
    return _IOC(_IOC_READ, typ, nr, size)


def IOW(typ, nr, size):
    return _IOC(_IOC_WRITE, typ, nr, size)


def IOWR(typ, nr, size):
    return _IOC(_IOC_READ | _IOC_WRITE, typ, nr, size)


_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
_libc.ioctl.restype = ctypes.c_int


def ioctl(fd, request, arg=None):
    """ioctl() that releases the GIL (ctypes) so blocking USB transfers don't stall other threads.

    arg may be None, an int (passed by value) or a ctypes object (passed by reference).
    """
    if arg is None:
        ptr = None
    elif isinstance(arg, int):
        ptr = ctypes.c_void_p(arg)
    else:
        ptr = ctypes.cast(ctypes.byref(arg), ctypes.c_void_p)
    ret = _libc.ioctl(fd, request, ptr)
    if ret < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return ret


class UeventMonitor:
    """Listens to kernel uevents so USB plug/unplug is noticed instantly (no udev/pyudev needed)."""

    NETLINK_KOBJECT_UEVENT = 15

    def __init__(self):
        self.sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, self.NETLINK_KOBJECT_UEVENT)
        self.sock.bind((0, 1))
        self.sock.settimeout(1.0)

    def receive(self):
        """Return a dict of the uevent, or None on timeout."""
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return None
        parts = data.split(b"\0")
        ev = {}
        for p in parts[1:]:
            if b"=" in p:
                k, v = p.split(b"=", 1)
                ev[k.decode(errors="replace")] = v.decode(errors="replace")
        return ev

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
