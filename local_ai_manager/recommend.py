"""Conservative local model suitability estimates (no guarantees or downloads)."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Recommendation:
    tier: str
    suggested_range: str
    context_guidance: str
    storage_status: str
    caveat: str


_CAVEAT = (
    "Conservative estimate only; not a guarantee of compatibility, fit, or inference speed. "
    "Actual behavior depends on quantization, context length, macOS overhead, and concurrent apps."
)


def _valid_finite(value: object, *, allow_zero: bool) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if not math.isfinite(value):
        return False
    return value >= 0 if allow_zero else value > 0


def compute_recommendation(
    ram_gib: float | None,
    storage_available_gib: float | None,
) -> Recommendation:
    if not _valid_finite(storage_available_gib, allow_zero=True):
        storage_status = "unavailable"
    elif storage_available_gib < 10.0:  # type: ignore[operator]
        storage_status = "low_under_10gib"
    elif storage_available_gib < 25.0:  # type: ignore[operator]
        storage_status = "modest_10_25gib"
    else:
        storage_status = "headroom_25gib_plus"

    if not _valid_finite(ram_gib, allow_zero=False):
        return Recommendation(
            tier="unavailable",
            suggested_range="unavailable (physical memory unknown)",
            context_guidance="unavailable",
            storage_status=storage_status,
            caveat=_CAVEAT,
        )

    if ram_gib <= 8.5:
        return Recommendation(
            tier="constrained_8gb",
            suggested_range="small quantized ~1B-4B models (e.g., Q4-class)",
            context_guidance="keep context modest (2k-4k) and avoid loading multiple models",
            storage_status=storage_status,
            caveat=_CAVEAT,
        )
    if ram_gib <= 16.5:
        return Recommendation(
            tier="moderate_16gb",
            suggested_range="quantized ~7B-8B models (e.g., Q4-class)",
            context_guidance="modest context (4k-8k) typically practical with routine apps open",
            storage_status=storage_status,
            caveat=_CAVEAT,
        )
    if ram_gib <= 32.5:
        return Recommendation(
            tier="comfortable_24_32gb",
            suggested_range="quantized ~14B models (e.g., Q4-class)",
            context_guidance="depends on context window and background memory pressure",
            storage_status=storage_status,
            caveat=_CAVEAT,
        )
    return Recommendation(
        tier="headroom_36gb_plus",
        suggested_range="larger quantized models (varies by architecture and quantization)",
        context_guidance="verify swap/pressure under real workloads before relying on long context",
        storage_status=storage_status,
        caveat=_CAVEAT,
    )
