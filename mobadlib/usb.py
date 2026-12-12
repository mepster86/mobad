"""Direct USB access through usbfs (/dev/bus/usb).

Talking to the adapter at the USB level (instead of via hidraw) lets mobad detach every kernel
driver (hid-nintendo, xpad, hid-generic) from the dongle, so nothing else -- Steam included --
can talk to it and confuse its host auto-detection. The dongle is then only reachable via mobad.
"""
import ctypes
import errno
import os
from dataclasses import dataclass, field

from .linux import IO, IOR, IOWR, ioctl

SYSFS_USB = "/sys/bus/usb/devices"


class usbdevfs_ioctl(ctypes.Structure):
    _fields_ = [("ifno", ctypes.c_int), ("ioctl_code", ctypes.c_int), ("data", ctypes.c_void_p)]


class usbdevfs_bulktransfer(ctypes.Structure):
    _fields_ = [("ep", ctypes.c_uint), ("len", ctypes.c_uint), ("timeout", ctypes.c_uint),
                ("data", ctypes.c_void_p)]


class usbdevfs_ctrltransfer(ctypes.Structure):
    _fields_ = [("bRequestType", ctypes.c_uint8), ("bRequest", ctypes.c_uint8),
                ("wValue", ctypes.c_uint16), ("wIndex", ctypes.c_uint16), ("wLength", ctypes.c_uint16),
                ("timeout", ctypes.c_uint32), ("data", ctypes.c_void_p)]


USBDEVFS_CONTROL = IOWR("U", 0, ctypes.sizeof(usbdevfs_ctrltransfer))
USBDEVFS_BULK = IOWR("U", 2, ctypes.sizeof(usbdevfs_bulktransfer))
USBDEVFS_CLAIMINTERFACE = IOR("U", 15, ctypes.sizeof(ctypes.c_uint))
USBDEVFS_RELEASEINTERFACE = IOR("U", 16, ctypes.sizeof(ctypes.c_uint))
USBDEVFS_IOCTL = IOWR("U", 18, ctypes.sizeof(usbdevfs_ioctl))
USBDEVFS_RESET = IO("U", 20)
USBDEVFS_CLEAR_HALT = IOR("U", 21, ctypes.sizeof(ctypes.c_uint))
USBDEVFS_DISCONNECT = IO("U", 22)
USBDEVFS_CONNECT = IO("U", 23)

GONE_ERRNOS = {errno.ENODEV, errno.ESHUTDOWN, errno.ENOENT, errno.EIO}


def _read(path, default=""):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return default


@dataclass
class Endpoint:
    address: int
    kind: str  # "interrupt" | "bulk" | "control" | "iso"
    max_packet: int

    @property
    def is_in(self):
        return bool(self.address & 0x80)


@dataclass
class Interface:
    number: int
    cls: int
    subclass: int
    protocol: int
    driver: str
    endpoints: list = field(default_factory=list)

    def ep(self, direction_in, kind="interrupt"):
        for e in self.endpoints:
            if e.is_in == direction_in and e.kind == kind:
                return e
        return None


@dataclass
class UsbInfo:
    sysname: str  # e.g. "3-2" -- also the physical port path
    vid: int
    pid: int
    manufacturer: str
    product: str
    serial: str
    busnum: int
    devnum: int
    speed: str
    interfaces: list = field(default_factory=list)

    @property
    def ids(self):
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def devnode(self):
        return f"/dev/bus/usb/{self.busnum:03d}/{self.devnum:03d}"

    def to_dict(self):
        return {
            "port": self.sysname, "ids": self.ids, "vid": f"{self.vid:04x}", "pid": f"{self.pid:04x}",
            "manufacturer": self.manufacturer, "product": self.product, "serial": self.serial,
            "speed": self.speed,
            "interfaces": [{
                "number": i.number, "class": f"{i.cls:02x}", "subclass": f"{i.subclass:02x}",
                "protocol": f"{i.protocol:02x}", "driver": i.driver,
                "endpoints": [f"{e.address:02x}/{e.kind}/{e.max_packet}" for e in i.endpoints],
            } for i in self.interfaces],
        }


_EP_KINDS = {0: "control", 1: "iso", 2: "bulk", 3: "interrupt"}


def read_device(sysname):
    base = os.path.join(SYSFS_USB, sysname)
    vid = _read(os.path.join(base, "idVendor"))
    pid = _read(os.path.join(base, "idProduct"))
    if not vid or not pid:
        return None
    info = UsbInfo(
        sysname=sysname, vid=int(vid, 16), pid=int(pid, 16),
        manufacturer=_read(os.path.join(base, "manufacturer")),
        product=_read(os.path.join(base, "product")),
        serial=_read(os.path.join(base, "serial")),
        busnum=int(_read(os.path.join(base, "busnum"), "0") or 0),
        devnum=int(_read(os.path.join(base, "devnum"), "0") or 0),
        speed=_read(os.path.join(base, "speed")),
    )
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        entries = []
    for ent in entries:
        if not ent.startswith(sysname + ":"):
            continue
        ib = os.path.join(base, ent)
        try:
            iface = Interface(
                number=int(_read(os.path.join(ib, "bInterfaceNumber"), "0"), 16),
                cls=int(_read(os.path.join(ib, "bInterfaceClass"), "0"), 16),
                subclass=int(_read(os.path.join(ib, "bInterfaceSubClass"), "0"), 16),
                protocol=int(_read(os.path.join(ib, "bInterfaceProtocol"), "0"), 16),
                driver=os.path.basename(os.path.realpath(os.path.join(ib, "driver")))
                if os.path.exists(os.path.join(ib, "driver")) else "",
            )
        except ValueError:
            continue
        for e in sorted(os.listdir(ib)):
            if not e.startswith("ep_"):
                continue
            eb = os.path.join(ib, e)
            try:
                addr = int(_read(os.path.join(eb, "bEndpointAddress"), "0"), 16)
                attrs = int(_read(os.path.join(eb, "bmAttributes"), "0"), 16)
                maxp = int(_read(os.path.join(eb, "wMaxPacketSize"), "0"), 16)
            except ValueError:
                continue
            iface.endpoints.append(Endpoint(addr, _EP_KINDS[attrs & 3], maxp & 0x7FF))
        info.interfaces.append(iface)
    return info


def list_devices():
    out = []
    try:
        names = os.listdir(SYSFS_USB)
    except OSError:
        return out
    for name in sorted(names):
        if ":" in name or name.startswith("usb"):
            continue
        d = read_device(name)
        if d:
            out.append(d)
    return out


class UsbHandle:
    """An opened usbfs device with one claimed interface."""

    def __init__(self, info: UsbInfo):
        self.info = info
        self.fd = os.open(info.devnode, os.O_RDWR | os.O_CLOEXEC)
        self.claimed = []

    def detach_kernel_driver(self, ifno):
        req = usbdevfs_ioctl(ifno, USBDEVFS_DISCONNECT, None)
        try:
            ioctl(self.fd, USBDEVFS_IOCTL, req)
        except OSError as e:
            if e.errno != errno.ENODATA:  # ENODATA = no driver bound, fine
                raise

    def attach_kernel_driver(self, ifno):
        req = usbdevfs_ioctl(ifno, USBDEVFS_CONNECT, None)
        try:
            ioctl(self.fd, USBDEVFS_IOCTL, req)
        except OSError:
            pass

    def claim(self, ifno):
        self.detach_kernel_driver(ifno)
        n = ctypes.c_uint(ifno)
        try:
            ioctl(self.fd, USBDEVFS_CLAIMINTERFACE, n)
        except OSError:
            self.attach_kernel_driver(ifno)  # don't leave the device without its driver
            raise
        self.claimed.append(ifno)

    def read(self, ep, length, timeout_ms):
        """Interrupt/bulk IN. Returns bytes, or None on timeout."""
        buf = ctypes.create_string_buffer(length)
        bt = usbdevfs_bulktransfer(ep, length, timeout_ms, ctypes.cast(buf, ctypes.c_void_p))
        try:
            n = ioctl(self.fd, USBDEVFS_BULK, bt)
        except OSError as e:
            if e.errno == errno.ETIMEDOUT:
                return None
            raise
        return buf.raw[:n]

    def write(self, ep, data, timeout_ms=100):
        buf = ctypes.create_string_buffer(bytes(data), len(data))
        bt = usbdevfs_bulktransfer(ep, len(data), timeout_ms, ctypes.cast(buf, ctypes.c_void_p))
        return ioctl(self.fd, USBDEVFS_BULK, bt)

    def control(self, req_type, req, value, index, data_or_len, timeout_ms=200):
        if isinstance(data_or_len, int):
            buf = ctypes.create_string_buffer(data_or_len)
            length = data_or_len
        else:
            buf = ctypes.create_string_buffer(bytes(data_or_len), len(data_or_len))
            length = len(data_or_len)
        ct = usbdevfs_ctrltransfer(req_type, req, value, index, length, timeout_ms,
                                   ctypes.cast(buf, ctypes.c_void_p))
        n = ioctl(self.fd, USBDEVFS_CONTROL, ct)
        return buf.raw[:n]

    def hid_set_report(self, ifno, report_id, data):
        """Output report via the control pipe, for devices without an interrupt OUT endpoint."""
        return self.control(0x21, 0x09, (0x02 << 8) | report_id, ifno, data)

    def clear_halt(self, ep):
        try:
            ioctl(self.fd, USBDEVFS_CLEAR_HALT, ctypes.c_uint(ep))
        except OSError:
            pass

    def reset(self):
        try:
            ioctl(self.fd, USBDEVFS_RESET)
        except OSError:
            pass

    def close(self, reattach=True):
        if self.fd is None:
            return
        for ifno in self.claimed:
            try:
                ioctl(self.fd, USBDEVFS_RELEASEINTERFACE, ctypes.c_uint(ifno))
            except OSError:
                pass
            if reattach:
                self.attach_kernel_driver(ifno)
        self.claimed = []
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None
