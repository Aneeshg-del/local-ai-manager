# AGENTS.md

Shared instructions for coding and review agents working on `Aneeshg-del/local-ai-manager`.

## Invariants

- Python 3.10+ standard library only; macOS 14+ target (Apple Silicon and Intel; optimize for 8 GB RAM Macs).
- Read-only diagnostics over loopback HTTP only (`127.0.0.1`, `localhost`, `::1`); disable proxies and block all redirects.
- Bounded timeouts (≤ 15 s) and response size cap (1 MiB).
- Never add paid APIs, telemetry, downloads, model deletions, or settings modifications.
- Never claim guaranteed model compatibility or inference speed.
- Never commit secrets, personal data, private paths, or real model inventories.
- Never merge PRs, push directly to `main`, or publish releases without explicit maintainer approval.

## Repository map

| Area | Path |
|---|---|
| CLI entrypoint & share renderer | `local_ai_manager/cli.py` |
| Hardware & storage inspection | `local_ai_manager/hardware.py` |
| Loopback Ollama client | `local_ai_manager/ollama.py` |
| Conservative recommendations | `local_ai_manager/recommend.py` |
| Synthetic fixtures & tests | `tests/fixtures/`, `tests/test_local_ai_manager.py` |
| CI workflow | `.github/workflows/ci.yml` |
| Handoff log | `docs/HANDOFF.md` |

## Verification

```sh
python3 -m unittest discover -s tests -v
```
