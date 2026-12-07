"""
Where the large arrays of a reconstruction live: in RAM or in scratch files on disk.

    storage = ScratchStorage("auto", scratch_dir)
    storage.plan({"projections": nbytes, "volume": nbytes}, extra=import_bytes)
    projections = storage.allocate("projections", shape)
    ...
    storage.release("projections"); storage.cleanup()

Modes:
    "auto"  RAM for as many arrays as fit in the available memory (in the order given to plan), the rest on disk
    "ram"   everything in RAM; an array falls back to disk only if the allocation itself fails
    "disk"  everything in memory-mapped scratch files

From RekoSoft's tasks/storage.py.
"""
import ctypes
import logging
import os
import sys
import uuid

import numpy as np

log = logging.getLogger(__name__)

STORAGE_MODES = ("auto", "ram", "disk")
GB = 1024 ** 3


def memory_info():
    """(available, total) physical memory in bytes, or (None, None) if unknown."""
    try:
        import psutil
        vm = psutil.virtual_memory()
        return int(vm.available), int(vm.total)
    except ImportError:
        pass
    if sys.platform == "win32":
        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = MemoryStatusEx()
        status.dwLength = ctypes.sizeof(MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullAvailPhys), int(status.ullTotalPhys)
        return None, None
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                key, value = line.split(":", 1)
                info[key] = int(value.split()[0]) * 1024
        return info.get("MemAvailable", info.get("MemFree")), info.get("MemTotal")
    except (OSError, ValueError):
        return None, None


def ram_budget():
    """Bytes the reconstruction may put in RAM: the available memory minus a reserve for the OS, the GUI and the
    libraries (10 % of the total, at least 2 GB)."""
    available, total = memory_info()
    if available is None:
        return None
    return max(0, available - max(2 * GB, total // 10))


class ScratchStorage:
    def __init__(self, mode="auto", scratch_dir=None, prefix="rekosoft"):
        mode = (mode or "auto").lower()
        if mode not in STORAGE_MODES:
            raise ValueError(f"Unknown storage mode {mode!r}; use one of {', '.join(STORAGE_MODES)}")
        self.mode = mode
        self.scratch_dir = scratch_dir
        self.prefix = f"{prefix}_{uuid.uuid4().hex[:8]}"
        self.where = {}      # name -> "ram" | "disk" (planned)
        self.paths = {}      # name -> scratch file
        self.arrays = {}

    def plan(self, sizes, extra=0):
        """Decides RAM or disk for each array. sizes: {name: bytes}, in order of priority for RAM.
        extra: bytes that will be needed in RAM besides (e.g. the imported result)."""
        budget = ram_budget() if self.mode == "auto" else None
        remaining = None if budget is None else budget - extra
        for name, nbytes in sizes.items():
            if self.mode == "disk":
                self.where[name] = "disk"
            elif self.mode == "ram" or remaining is None:
                self.where[name] = "ram"
            elif nbytes <= remaining:
                self.where[name] = "ram"
                remaining -= nbytes
            else:
                self.where[name] = "disk"
        if self.mode == "auto":
            if budget is None:
                log.info("Storage: available memory unknown, keeping everything in RAM")
            else:
                log.info("Storage: %.1f GB of RAM usable, needed %s", budget / GB,
                         ", ".join(f"{name} {nbytes / GB:.2f} GB" for name, nbytes in sizes.items())
                         + (f", result {extra / GB:.2f} GB" if extra else ""))
        log.info("Storage: %s", ", ".join(f"{name} in {self.where[name].upper()}" for name in sizes))
        return dict(self.where)

    def _path(self, name, suffix):
        directory = self.scratch_dir or __import__("tempfile").gettempdir()
        path = os.path.join(directory, f"{self.prefix}_{name}{suffix}")
        self.paths[name] = path
        return path

    def allocate(self, name, shape, dtype=np.float32):
        """An uninitialised array in RAM, or a zero-filled memory-mapped scratch file. A failed RAM allocation falls
        back to disk."""
        if self.where.get(name, "disk" if self.mode == "disk" else "ram") == "ram":
            try:
                array = np.empty(shape, dtype=dtype)
                self.arrays[name] = array
                return array
            except MemoryError:
                log.warning("Storage: not enough memory for %s (%.2f GB), using a scratch file instead", name,
                            np.prod(shape) * np.dtype(dtype).itemsize / GB)
                self.where[name] = "disk"
        self.where[name] = "disk"
        path = self._path(name, ".npy")
        log.debug("Storage: %s in %s", name, path)
        array = np.lib.format.open_memmap(path, mode="w+", dtype=dtype, shape=tuple(shape))
        self.arrays[name] = array
        return array

    def in_ram(self, name):
        return self.where.get(name) == "ram"

    def release(self, name):
        """Drops this object's reference (the memory is freed once the caller drops its references too)."""
        array = self.arrays.pop(name, None)
        if isinstance(array, np.memmap):
            array.flush()

    def cleanup(self):
        self.arrays.clear()
        for path in self.paths.values():
            try:
                os.remove(path)
            except OSError:
                pass
        self.paths.clear()
