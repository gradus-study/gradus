"""Linux one-shot launcher: no sockets, bounded output; inherited across exec.

No RLIMIT_AS: the production image uses the ECL Maxima runtime.
The parent bounds the aggregate resident memory of the new process group.
"""

import ctypes
import errno
import os
import platform
import resource
import sys


class Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]


class Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("filters", ctypes.POINTER(Filter))]


def restrict_network():
    # Deny socket creation, including inherited-filter descendants. Unsupported
    # platforms fail closed instead of silently launching an unsandboxed CAS.
    machine = platform.machine()
    if machine == "x86_64":
        audit_arch, socket_calls = 0xC000003E, (41, 53)
    elif machine == "aarch64":
        audit_arch, socket_calls = 0xC00000B7, (198, 199)
    else:
        raise RuntimeError("unsupported_sandbox_platform")
    rules = [
        Filter(0x20, 0, 0, 4),  # seccomp_data.arch
        Filter(0x15, 1, 0, audit_arch),
        Filter(0x06, 0, 0, 0x80000000),  # kill on ABI mismatch
        Filter(0x20, 0, 0, 0),  # seccomp_data.nr
        Filter(0x45, 0, 1, 0x40000000),  # reject x32 ABI
        Filter(0x06, 0, 0, 0x00050000 | errno.EPERM),
    ]
    for call in socket_calls:
        rules += [Filter(0x15, 0, 1, call), Filter(0x06, 0, 0, 0x00050000 | errno.EPERM)]
    rules.append(Filter(0x06, 0, 0, 0x7FFF0000))
    filters = (Filter * len(rules))(*rules)
    program = Program(len(rules), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, ctypes.byref(program), 0, 0):
        raise OSError(ctypes.get_errno(), "seccomp_unavailable")


def main():
    restrict_network()
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024**2, 1024**2))
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
