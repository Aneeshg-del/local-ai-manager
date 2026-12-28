"""CLI for local-ai-manager (read-only, loopback-only, zero telemetry)."""

from __future__ import annotations

import argparse
import math
import re
import sys
from typing import Sequence

from . import __version__
from .hardware import HardwareInfo, collect_hardware
from .ollama import (
    DEFAULT_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    InventoryResult,
    OllamaClientError,
    RunningResult,
    ServerStatus,
    fetch_models,
    fetch_running,
    fetch_status,
    validate_loopback_base_url,
)
from .recommend import compute_recommendation

SCHEMA_VERSION = "1"
_SAFE_OS_NAMES = frozenset({"macOS", "Linux", "Windows", "unknown"})
_SAFE_ARCHS = frozenset({"arm64", "x86_64", "i386", "aarch64"})
_SAFE_OS_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,2}$")
_SAFE_OLLAMA_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,3}(?:-[A-Za-z0-9._-]+)?$")
_SAFE_STATUSES = frozenset(
    {
        "ok",
        "stopped",
        "timeout",
        "redirect_blocked",
        "non_loopback_url",
        "http_error",
        "malformed_response",
        "oversized_response",
        "invalid_timeout",
        "unavailable",
    }
)


def _safe_enum(value: object, allowed: frozenset[str], fallback: str = "unavailable") -> str:
    return value if isinstance(value, str) and value in allowed else fallback


def _safe_regex(value: object, pattern: re.Pattern[str]) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else "unavailable"


def _safe_finite_number(value: object, decimals: int = 1) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unavailable"
    if not math.isfinite(value) or value < 0:
        return "unavailable"
    return f"{value:.{decimals}f}"


def _fmt_gib(value_bytes: int | None) -> str:
    if value_bytes is None:
        return "unavailable"
    return f"{value_bytes / (1024 ** 3):.2f} GiB"


def _fmt_opt(value: object) -> str:
    return "unavailable" if value is None else str(value)


def _add_ollama_args(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Loopback Ollama HTTP URL (default: {DEFAULT_BASE_URL}).",
    )
    cmd.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Request timeout in seconds, 0.1-15.0 (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )


def _validate_conn_args(base_url: str, timeout: float) -> str | None:
    try:
        validate_loopback_base_url(base_url)
    except OllamaClientError as exc:
        return exc.detail
    if not math.isfinite(timeout) or not (0.1 <= timeout <= 15.0):
        return "Timeout must be between 0.1 and 15.0 seconds."
    return None


def render_share_report(
    hw: HardwareInfo,
    server: ServerStatus,
    inventory: InventoryResult,
    running: RunningResult,
) -> str:
    os_name = _safe_enum(hw.os_name, _SAFE_OS_NAMES, "unknown")
    os_ver = _safe_regex(hw.os_version, _SAFE_OS_VERSION_RE)
    arch = _safe_enum(hw.architecture, _SAFE_ARCHS)
    ram_gib = _safe_finite_number(hw.physical_memory_gib, 1)
    storage_gib = _safe_finite_number(hw.storage_available_gib, 1)
    safe_server_status = _safe_enum(server.status, _SAFE_STATUSES)
    safe_server_ver = _safe_regex(server.version, _SAFE_OLLAMA_VERSION_RE)

    rec = compute_recommendation(hw.physical_memory_gib, hw.storage_available_gib)
    if inventory.status == "ok":
        inv_count = str(len(inventory.models))
        known_sizes = [
            m.size_bytes
            for m in inventory.models
            if isinstance(m.size_bytes, int) and not isinstance(m.size_bytes, bool) and m.size_bytes >= 0
        ]
        inv_total = (
            _safe_finite_number(sum(known_sizes) / (1024 ** 3), 2)
            if len(known_sizes) == len(inventory.models)
            else "unavailable"
        )
    else:
        inv_count = "unavailable"
        inv_total = "unavailable"

    if running.status == "ok":
        run_count = str(len(running.models))
        known_vram = [
            m.size_vram_bytes
            for m in running.models
            if isinstance(m.size_vram_bytes, int) and not isinstance(m.size_vram_bytes, bool) and m.size_vram_bytes >= 0
        ]
        run_vram = (
            _safe_finite_number(sum(known_vram) / (1024 ** 3), 2)
            if len(known_vram) == len(running.models)
            else "unavailable"
        )
    else:
        run_count = "unavailable"
        run_vram = "unavailable"

    lines = [
        f"schema_version: {SCHEMA_VERSION}",
        "tool: local-ai-manager",
        "mode: share",
        f"os_name: {os_name}",
        f"os_version: {os_ver}",
        f"architecture: {arch}",
        f"physical_memory_gib: {ram_gib}",
        f"storage_available_gib: {storage_gib}",
        f"ollama_binary_present: {'yes' if hw.ollama_binary_present is True else 'no'}",
        f"ollama_server_status: {safe_server_status}",
        f"ollama_version: {safe_server_ver}",
        f"installed_model_count: {inv_count}",
        f"installed_models_total_gib: {inv_total}",
        f"running_model_count: {run_count}",
        f"running_models_vram_gib: {run_vram}",
        f"recommend_tier: {rec.tier}",
        f"storage_headroom_status: {rec.storage_status}",
        "caveat: estimate_only_not_guaranteed_compatibility_or_performance",
        "redaction_note: allowlisted_fields_only_no_guarantee_for_appended_text",
        "report_status: complete",
    ]
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m local_ai_manager",
        description="Read-only macOS hardware and local Ollama loopback inspector.",
    )
    parser.add_argument("--version", action="version", version=f"local-ai-manager {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Inspect hardware, available storage, and Ollama availability.")
    _add_ollama_args(p_doc)

    p_mod = sub.add_parser("models", help="List installed Ollama models and storage sizes.")
    _add_ollama_args(p_mod)

    p_run = sub.add_parser("running", help="List currently loaded Ollama models and reported runners.")
    _add_ollama_args(p_run)

    p_rec = sub.add_parser("recommend", help="Show conservative hardware-based suitability estimates.")
    p_rec.add_argument("--ram-gib", type=float, default=None, help="Override RAM in GiB (synthetic testing).")
    p_rec.add_argument("--storage-gib", type=float, default=None, help="Override free storage in GiB.")

    p_rep = sub.add_parser("report", help="Generate a diagnostic report (stdout only).")
    p_rep.add_argument("--share", action="store_true", help="Emit allowlisted, privacy-filtered output.")
    _add_ollama_args(p_rep)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "recommend":
        if args.ram_gib is not None and (not math.isfinite(args.ram_gib) or args.ram_gib <= 0):
            sys.stderr.write("error: --ram-gib must be a finite positive number.\n")
            return 2
        if args.storage_gib is not None and (not math.isfinite(args.storage_gib) or args.storage_gib < 0):
            sys.stderr.write("error: --storage-gib must be a finite non-negative number.\n")
            return 2
        hw = collect_hardware()
        ram = args.ram_gib if args.ram_gib is not None else hw.physical_memory_gib
        free = args.storage_gib if args.storage_gib is not None else hw.storage_available_gib
        rec = compute_recommendation(ram, free)
        sys.stdout.write(
            "\n".join(
                [
                    "Local model suitability (conservative estimate)",
                    f"  RAM (GiB): {_fmt_opt(ram)}",
                    f"  Available storage (GiB): {_fmt_opt(free)}",
                    f"  Tier: {rec.tier}",
                    f"  Suggested range: {rec.suggested_range}",
                    f"  Context guidance: {rec.context_guidance}",
                    f"  Storage status: {rec.storage_status}",
                    f"  Caveat: {rec.caveat}",
                ]
            )
            + "\n"
        )
        return 0

    err = _validate_conn_args(args.base_url, args.timeout)
    if err is not None:
        sys.stderr.write(f"error: {err}\n")
        return 2

    if args.command == "doctor":
        hw = collect_hardware()
        server = fetch_status(args.base_url, args.timeout)
        sys.stdout.write(
            "\n".join(
                [
                    "Local AI Manager — Doctor (read-only)",
                    f"  OS: {hw.os_name} {_fmt_opt(hw.os_version)}",
                    f"  Architecture: {_fmt_opt(hw.architecture)}",
                    f"  Physical memory: {_fmt_opt(hw.physical_memory_gib)} GiB",
                    f"  Available storage: {_fmt_opt(hw.storage_available_gib)} GiB (of {_fmt_opt(hw.storage_total_gib)} GiB)",
                    f"  Ollama binary present: {'yes' if hw.ollama_binary_present else 'no'}",
                    f"  Ollama loopback status: {server.status}",
                    f"  Ollama version: {_fmt_opt(server.version)}",
                    "  Note: No network calls leave loopback; no models are downloaded or modified.",
                ]
            )
            + "\n"
        )
        return 0

    if args.command == "models":
        inv = fetch_models(args.base_url, args.timeout)
        if inv.status != "ok":
            sys.stdout.write(f"Installed models unavailable (status: {inv.status}).\n")
            return 1
        if not inv.models:
            sys.stdout.write("No installed models reported by local Ollama.\n")
            return 0
        total_known = [m.size_bytes for m in inv.models if m.size_bytes is not None]
        lines = [f"Installed models ({len(inv.models)}):"]
        for m in inv.models:
            meta = ", ".join(p for p in (m.parameter_size, m.quantization_level) if p)
            suffix = f" [{meta}]" if meta else ""
            lines.append(f"  - {m.name}: {_fmt_gib(m.size_bytes)}{suffix}")
        if len(total_known) == len(inv.models):
            lines.append(f"Total reported size: {_fmt_gib(sum(total_known))}")
        else:
            lines.append("Total reported size: unavailable (one or more sizes missing)")
        sys.stdout.write("\n".join(lines) + "\n")
        return 0

    if args.command == "running":
        run = fetch_running(args.base_url, args.timeout)
        if run.status != "ok":
            sys.stdout.write(f"Running models unavailable (status: {run.status}).\n")
            return 1
        if not run.models:
            sys.stdout.write("No models currently loaded in local Ollama.\n")
            return 0
        lines = [f"Running models ({len(run.models)}):"]
        for m in run.models:
            lines.append(f"  - {m.name}: size={_fmt_gib(m.size_bytes)}, vram={_fmt_gib(m.size_vram_bytes)}, runner={_fmt_opt(m.runner)}")
        sys.stdout.write("\n".join(lines) + "\n")
        return 0

    if args.command == "report":
        hw = collect_hardware()
        server = fetch_status(args.base_url, args.timeout)
        inv = fetch_models(args.base_url, args.timeout) if server.status == "ok" else InventoryResult(status=server.status)
        run = fetch_running(args.base_url, args.timeout) if server.status == "ok" else RunningResult(status=server.status)
        if args.share:
            sys.stdout.write(render_share_report(hw, server, inv, run))
            return 0
        rec = compute_recommendation(hw.physical_memory_gib, hw.storage_available_gib)
        sys.stdout.write(
            "\n".join(
                [
                    "Local AI Manager — Report (read-only)",
                    f"  OS: {hw.os_name} {_fmt_opt(hw.os_version)} ({_fmt_opt(hw.architecture)})",
                    f"  RAM: {_fmt_opt(hw.physical_memory_gib)} GiB | Free storage: {_fmt_opt(hw.storage_available_gib)} GiB",
                    f"  Ollama binary: {'yes' if hw.ollama_binary_present else 'no'} | Server: {server.status} (v{_fmt_opt(server.version)})",
                    f"  Installed models: {len(inv.models) if inv.status == 'ok' else 'unavailable'}",
                    f"  Running models: {len(run.models) if run.status == 'ok' else 'unavailable'}",
                    f"  Suitability tier: {rec.tier} (estimate only)",
                    "  Tip: Use `report --share` for allowlisted privacy-filtered output.",
                ]
            )
            + "\n"
        )
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2
