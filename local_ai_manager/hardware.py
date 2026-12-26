"""Read-only hardware and storage inspection with graceful fallbacks."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import subprocess
import time

_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,2}$")
_SAFE_ARCHS = frozenset({"arm64", "x86_64", "i386", "aarch64"})
_OLLAMA_FALLBACK_PATHS = (
    "/opt/homebrew/bin/ollama",
    "/usr/local/bin/ollama",
    "/Applications/Ollama.app/Contents/Resources/ollama",
)


@dataclass(frozen=True)
class HardwareInfo:
    os_name: str
    os_version: str | None
    architecture: str | None
    physical_memory_bytes: int | None
    storage_total_bytes: int | None
    storage_available_bytes: int | None
    ollama_binary_present: bool

    @property
    def physical_memory_gib(self) -> float | None:
        if self.physical_memory_bytes is None:
            return None
        return round(self.physical_memory_bytes / (1024 ** 3), 1)

    @property
    def storage_total_gib(self) -> float | None:
        if self.storage_total_bytes is None:
            return None
        return round(self.storage_total_bytes / (1024 ** 3), 1)

    @property
    def storage_available_gib(self) -> float | None:
        if self.storage_available_bytes is None:
            return None
        return round(self.storage_available_bytes / (1024 ** 3), 1)


def _run_read_only(cmd: list[str], timeout: float = 3.0, max_bytes: int = 4096) -> str | None:
    """Run a fixed read-only native command with a wall-clock timeout and stdout cap."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    selector = selectors.DefaultSelector()
    overflow = False
    timed_out = False
    try:
        selector.register(proc.stdout, selectors.EVENT_READ)
        fd = proc.stdout.fileno()

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            events = selector.select(remaining)
            if not events:
                timed_out = True
                break
            data = os.read(fd, min(4096, max_bytes + 1 - len(chunks)))
            if not data:
                break
            chunks.extend(data)
            if len(chunks) > max_bytes:
                overflow = True
                break
        if timed_out or overflow:
            proc.kill()
            proc.wait()
            return None
        remaining = max(0.0, deadline - time.monotonic())
        proc.wait(timeout=remaining)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        proc.wait()
        return None
    finally:
        selector.close()
        proc.stdout.close()
    if proc.returncode != 0:
        return None
    lines = chunks.decode("utf-8", errors="ignore").strip().splitlines()
    return lines[0].strip() if lines else None


def detect_ollama_binary() -> bool:
    if shutil.which("ollama") is not None:
        return True
    for candidate in _OLLAMA_FALLBACK_PATHS:
        path = Path(candidate)
        if path.is_file():
            return True
    return False


def _sanitize_version(raw: str | None) -> str | None:
    if raw and _VERSION_RE.fullmatch(raw):
        return raw
    return None


def _sanitize_arch(raw: str | None) -> str | None:
    if raw and raw in _SAFE_ARCHS:
        return raw
    return None


def _parse_uint(raw: str | None) -> int | None:
    if raw and raw.isdigit():
        value = int(raw)
        return value if value >= 0 else None
    return None


def _detect_storage(target: Path) -> tuple[int | None, int | None]:
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return None, None
    return int(usage.total), int(usage.free)


def collect_hardware() -> HardwareInfo:
    """Gather minimal, non-identifying hardware and storage metrics."""
    sys_name = platform.system() or "unknown"
    os_name = "macOS" if sys_name == "Darwin" else sys_name if sys_name in ("Linux", "Windows") else "unknown"

    os_version: str | None = None
    arch: str | None = None
    mem_bytes: int | None = None

    if sys_name == "Darwin":
        os_version = _sanitize_version(_run_read_only(["/usr/bin/sw_vers", "-productVersion"]))
        arch = _sanitize_arch(_run_read_only(["/usr/bin/uname", "-m"]))
        mem_bytes = _parse_uint(_run_read_only(["/usr/sbin/sysctl", "-n", "hw.memsize"]))
        data_vol = Path("/System/Volumes/Data")
        storage_root = data_vol if data_vol.is_dir() else Path("/")
    else:
        arch = _sanitize_arch(platform.machine() or None)
        storage_root = Path("/")
        # Best-effort Linux MemTotal without external dependencies.
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            try:
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            mem_bytes = int(parts[1]) * 1024
                        break
            except OSError:
                mem_bytes = None

    total_b, avail_b = _detect_storage(storage_root)
    return HardwareInfo(
        os_name=os_name,
        os_version=os_version,
        architecture=arch,
        physical_memory_bytes=mem_bytes,
        storage_total_bytes=total_b,
        storage_available_bytes=avail_b,
        ollama_binary_present=detect_ollama_binary(),
    )
