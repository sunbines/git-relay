"""Local CPU information from Windows without launching a subprocess."""

from __future__ import annotations

import ctypes
import os
import re
import struct
import sys
import textwrap
from ctypes import wintypes
from dataclasses import dataclass, field

from relay_common import RelayError, format_size


# Win32 LOGICAL_PROCESSOR_RELATIONSHIP values and record headers. The
# variable-length GROUP_AFFINITY array follows the fixed fields of each record.
_RELATION_ALL = 0xFFFF
_CORE, _NUMA, _CACHE, _PACKAGE, _NUMA_EX = 0, 1, 2, 3, 6
_RECORD_HEADER = struct.Struct("<II")
_PROCESSOR_HEADER = struct.Struct("<22xH")
_NUMA_HEADER = struct.Struct("<I18xH")
_CACHE_HEADER = struct.Struct("<BBHIi")
_CACHE_TYPES = {0: "", 1: "i", 2: "d", 3: " trace"}

# IsProcessorFeaturePresent reports a documented subset of CPU capabilities.
_FEATURES = {
    2: "cx8", 3: "mmx", 6: "sse", 7: "3dnow", 8: "tsc", 9: "pae",
    10: "sse2", 12: "nx", 13: "sse3", 14: "cx16", 17: "xsave", 19: "neon",
    22: "fsgsbase", 28: "rdrand", 29: "armv8", 30: "armv8-crypto", 31: "crc32",
    32: "rdtscp", 33: "rdpid", 34: "lse", 35: "monitorx", 36: "ssse3",
    37: "sse4_1", 38: "sse4_2", 39: "avx", 40: "avx2", 41: "avx512f",
    42: "erms", 46: "sve", 47: "sve2", 60: "bmi2",
}


class _SystemInfo(ctypes.Structure):
    _fields_ = (
        ("architecture", ctypes.c_uint16), ("reserved", ctypes.c_uint16), ("page_size", ctypes.c_uint32),
        ("minimum_address", ctypes.c_void_p), ("maximum_address", ctypes.c_void_p),
        ("active_mask", ctypes.c_size_t), ("processor_count", ctypes.c_uint32),
        ("processor_type", ctypes.c_uint32), ("allocation_granularity", ctypes.c_uint32),
        ("processor_level", ctypes.c_uint16), ("processor_revision", ctypes.c_uint16),
    )


@dataclass
class _Topology:
    cores: list[set[int]] = field(default_factory=list)
    sockets: list[set[int]] = field(default_factory=list)
    numa: dict[int, set[int]] = field(default_factory=dict)
    caches: dict[tuple[int, int], list[int]] = field(default_factory=dict)


def _parse_topology(data: bytes, pointer_size: int) -> _Topology:
    """Read CPU, cache and NUMA relationships from a Win32 topology buffer."""
    affinity = struct.Struct("<QH6x" if pointer_size == 8 else "<IH6x")

    def logical_cpus(record: bytes, offset: int, group_count: int) -> set[int]:
        if offset + group_count * affinity.size > len(record):
            raise RelayError("Windows reported an incomplete CPU affinity record")
        cpus = set()
        for i in range(group_count):
            mask, group = affinity.unpack_from(record, offset + i * affinity.size)
            # Give each group a different range. Windows processor groups use
            # numbers 0 through 63, even when some positions are unused.
            cpus.update(group * 64 + cpu for cpu in range(pointer_size * 8) if mask & (1 << cpu))
        return cpus

    topology = _Topology()
    offset = 0
    try:
        while offset < len(data):
            relation, size = _RECORD_HEADER.unpack_from(data, offset)
            if size < _RECORD_HEADER.size or offset + size > len(data):
                raise RelayError("Windows reported an invalid CPU topology record")
            record = data[offset + _RECORD_HEADER.size:offset + size]
            if relation in (_CORE, _PACKAGE):
                group_count, = _PROCESSOR_HEADER.unpack_from(record)
                cpus = logical_cpus(record, _PROCESSOR_HEADER.size, group_count)
                (topology.cores if relation == _CORE else topology.sockets).append(cpus)
            elif relation in (_NUMA, _NUMA_EX):
                node, group_count = _NUMA_HEADER.unpack_from(record)
                # Older Windows versions reserve the group-count field and
                # supply one affinity even when the field is zero.
                cpus = logical_cpus(record, _NUMA_HEADER.size, group_count or 1)
                topology.numa.setdefault(node, set()).update(cpus)
            elif relation == _CACHE:
                level, _, _, cache_size, cache_type = _CACHE_HEADER.unpack_from(record)
                topology.caches.setdefault((level, cache_type), []).append(cache_size)
            offset += size
    except struct.error as exc:
        raise RelayError("Windows reported an incomplete CPU topology record") from exc
    return topology


def _topology_buffer(kernel) -> bytes:
    query = kernel.GetLogicalProcessorInformationEx
    query.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
    query.restype = wintypes.BOOL
    size = wintypes.DWORD()
    buffer = None
    for _ in range(3):
        if query(_RELATION_ALL, buffer, ctypes.byref(size)):
            return buffer.raw[:size.value] if buffer is not None else b""
        error = ctypes.get_last_error()
        if error != 122 or not size.value:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(error)
        buffer = ctypes.create_string_buffer(size.value)
    raise RelayError("CPU topology changed while Windows was reporting it")


def _registry_identity() -> dict[str, str | int]:
    # This volatile hardware key is available without starting WMI or reading
    # the installed operating system's configuration files.
    import winreg

    identity: dict[str, str | int] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            for name in ("Identifier", "ProcessorNameString", "VendorIdentifier", "~MHz"):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                    identity[name] = value.strip() if isinstance(value, str) else value
                except OSError:
                    continue
    except OSError:
        pass
    return identity


def _cpu_list(cpus: set[int]) -> str:
    if not cpus:
        return "n/a"
    ordered = sorted(cpus)
    start = end = ordered[0]
    ranges = []
    for cpu in ordered[1:]:
        if cpu != end + 1:
            ranges.append(f"{start}-{end}" if start != end else str(start))
            start = cpu
        end = cpu
    ranges.append(f"{start}-{end}" if start != end else str(start))
    return ",".join(ranges)


def _format_summary(info: _SystemInfo, identity: dict[str, str | int], topology: _Topology,
                    features: set[int]) -> str:
    architecture, modes = {
        0: ("i686", "32-bit"), 5: ("arm", "32-bit"), 6: ("ia64", "64-bit"),
        9: ("x86_64", "32-bit, 64-bit"), 12: ("aarch64", "64-bit"),
    }.get(info.architecture, ("n/a", "n/a"))
    logical_cpus = set().union(*topology.cores, *topology.sockets, *topology.numa.values())
    threads = sorted({len(core) for core in topology.cores if core})
    cores_per_socket = [sum(not core.isdisjoint(socket) for core in topology.cores)
                        for socket in topology.sockets]
    fields = [
        ("Architecture:", architecture), ("  CPU op-mode(s):", modes),
        ("  Byte Order:", f"{sys.byteorder.title()} Endian"),
        ("  Page size:", format_size(info.page_size) if info.page_size else "n/a"),
        ("CPU(s):", str(len(logical_cpus) or os.cpu_count() or "n/a")),
        ("  On-line CPU(s) list:", _cpu_list(logical_cpus)),
        ("Vendor ID:", str(identity.get("VendorIdentifier", "n/a"))),
        ("  Model name:", str(identity.get("ProcessorNameString", "n/a"))),
    ]
    for label in ("Family", "Model", "Stepping"):
        match = re.search(rf"\b{label}\s+(\d+)", str(identity.get("Identifier", "")), re.IGNORECASE)
        if match:
            fields.append((f"  {'CPU family' if label == 'Family' else label}:", match.group(1)))
    fields.extend((
        ("  Thread(s) per core:", ", ".join(map(str, threads)) or "n/a"),
        ("  Core(s) per socket:", ", ".join(map(str, sorted(set(cores_per_socket)))) or "n/a"),
        ("  Core(s):", str(len(topology.cores) or "n/a")),
        ("  Socket(s):", str(len(topology.sockets) or "n/a")),
        ("  CPU MHz (reported):", str(identity.get("~MHz", "n/a"))),
        ("  Flags (Windows):", " ".join(name for flag, name in _FEATURES.items() if flag in features) or "n/a"),
        ("Virtualization features:", ""),
        ("  Virtualization firmware:", "enabled" if 21 in features else "not reported"),
        ("  Second-level translation:", "available" if 20 in features else "not reported"),
    ))
    if topology.caches:
        fields.append(("Caches (sum of all):", ""))
        for (level, cache_type), sizes in sorted(topology.caches.items(), key=lambda entry: (entry[0][0], -entry[0][1])):
            suffix = _CACHE_TYPES.get(cache_type, "")
            instances = "instance" if len(sizes) == 1 else "instances"
            fields.append((f"  L{level}{suffix}:", f"{format_size(sum(sizes))} ({len(sizes)} {instances})"))
    if topology.numa:
        fields.extend((("NUMA:", ""), ("  NUMA node(s):", str(len(topology.numa)))))
        for node, cpus in sorted(topology.numa.items()):
            fields.append((f"  NUMA node{node} CPU(s):", _cpu_list(cpus)))

    width = max(len(label) for label, _ in fields) + 2
    lines = []
    for label, value in fields:
        if not value:
            lines.append(label)
            continue
        prefix = label.ljust(width)
        lines.append(textwrap.fill(value, width=96, initial_indent=prefix,
                                   subsequent_indent=" " * width, break_long_words=False,
                                   break_on_hyphens=False))
    return "\n".join(lines) + "\n"


def windows_cpu_summary() -> str:
    """Read and render Windows processor topology, identity, and capabilities."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    info = _SystemInfo()
    get_system_info = kernel.GetNativeSystemInfo
    get_system_info.argtypes = (ctypes.POINTER(_SystemInfo),)
    get_system_info.restype = None
    get_system_info(ctypes.byref(info))
    topology = _parse_topology(_topology_buffer(kernel), struct.calcsize("P"))
    feature_present = kernel.IsProcessorFeaturePresent
    feature_present.argtypes = (wintypes.DWORD,)
    feature_present.restype = wintypes.BOOL
    features = {flag for flag in (*_FEATURES, 20, 21) if feature_present(flag)}
    return _format_summary(info, _registry_identity(), topology, features)
