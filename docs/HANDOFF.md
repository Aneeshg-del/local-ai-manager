# Agent Handoff Log

Coordination log for agents and human maintainers on `local-ai-manager`. Never record secrets, personal data, private paths, or fabricated test results.

## Active handoffs

### 2026-12-26 — Initial v0.1 CLI implementation (`feat/v0.1-cli`)

- **Base commit:** `346a122` (`main`)
- **Scope:** Implemented `doctor`, `models`, `running`, `recommend`, and `report --share` using Python stdlib only, loopback-only HTTP client (no proxies, redirects blocked, bounded timeout and 1 MiB response cap), synthetic fixtures, unit tests, docs, and deduplicated Linux/macOS CI.
- **Verification:** See PR description for exact local test output and GitHub Actions matrix status.
- **Approvals:** Maintainer review and approval required before merging or publishing a release.

### 2026-12-28 — Runner awareness (v0.1.1 candidate)

- **Base:** `5e1b31e` (`main`).
- **Scope:** Preserve optional `/api/ps` runner identifiers in `running`; reject malformed or oversized identifiers; do not infer actual hardware acceleration. Omit runner identifiers from `report --share` (schema unchanged).
- **Verification:** 18/18 unittest cases passed in Linux scratch checkout (including ephemeral loopback fixture server); `--version` returned `0.1.1`. No real Ollama daemon or paid API was contacted. macOS CI remains required.
- **Approvals:** No merge, tag or release until maintainer approval.

### 2027-01-01 — Malformed input resilience

- **Base:** `2bc949be9bd7c9b1c6ff1324616bfc74ce204631` (main).
- **Scope:** Convert malformed URL parser errors into safe typed errors, reject ambiguous authorities and control characters, handle JSON decoder limit failures, and treat out-of-range byte counts as unavailable. No new routes, dependencies, or share-report fields.
- **Verification:** Linux, Python 3.12.16; all 17 source blob hashes matched the base. Original suite: 18/18 passed. Three added regression cases reproduced failures on the unmodified code; patched suite: 21/21 passed. Synthetic loopback only. Invalid CLI URL returned exit 2 with a fixed diagnostic. `git diff --check` passed.
- **Limitations:** No live Ollama instance or macOS hardware was tested; await hosted Python 3.10–3.13 Linux/macOS matrix. No version bump, tag, or release.
- **Approvals:** Maintainer review required before merge or release.
