# Local AI Manager (`local-ai-manager`)

Read-only, local-first CLI for checking macOS hardware readiness and local Ollama loopback status.

- **Python 3.10+ standard library only** (zero runtime dependencies).
- **Loopback-only:** connects strictly to numeric `http://127.0.0.1:11434` (or explicit `[::1]`; literal `localhost` is normalized to `127.0.0.1` to prevent DNS/`/etc/hosts` redirection) with HTTP proxies disabled, redirects blocked, a bounded timeout (default `3.0s`, max `15.0s`), and a `1 MiB` response cap.
- **Safe & read-only:** no paid APIs, telemetry, model downloads, deletions, or settings changes.
- **Target:** macOS 14+ (Apple Silicon and Intel); also runs on Linux for fixture tests and development.

## Quickstart

You need Git and Python 3.10 or newer. No Python packages, virtual environment, model download, or Ollama installation is required to try the recommendation command.

```sh
git clone https://github.com/Aneeshg-del/local-ai-manager.git
cd local-ai-manager
python3 --version
python3 -m local_ai_manager --help
python3 -m local_ai_manager recommend --ram-gib 8 --storage-gib 40
```

The final command uses hypothetical hardware values (8 GiB RAM, 40 GiB free storage). It reports `constrained_8gb` and `headroom_25gib_plus`, not a benchmark or a guarantee that a model will run. Omit the overrides to use detected hardware.

### Inspect your Mac and existing Ollama installation

Run the following from the cloned repository:

```sh
python3 -m local_ai_manager doctor
python3 -m local_ai_manager models
python3 -m local_ai_manager running
python3 -m local_ai_manager recommend
python3 -m local_ai_manager report --share
```

If Ollama is not running, `doctor` still reports available hardware information; `models` and `running` report that inventory is unavailable (exit 1). The tool never starts the daemon automatically. Review `report --share` output before pasting it into a public issue.

## Commands

| Command | Purpose |
|---|---|
| `doctor [--base-url URL] [--timeout SEC]` | Inspect OS, architecture, physical RAM, available storage, Ollama binary presence, and local loopback server status. |
| `models [--base-url URL] [--timeout SEC]` | List installed model inventory and reported storage sizes from `GET /api/tags`. |
| `running [--base-url URL] [--timeout SEC]` | List currently loaded models, reported VRAM usage and optional runner identifier from `GET /api/ps`. |
| `recommend [--ram-gib N] [--storage-gib N]` | Show conservative hardware-based model suitability tiers (estimates only — never guarantees compatibility or speed). |
| `report [--share] [--base-url URL] [--timeout SEC]` | Print a diagnostic report to stdout. With `--share`, emits strictly allowlisted fields and omits model names, hostnames, usernames, paths, URLs, and raw errors. |

## Privacy & limitations

- `running` displays the runner reported by Ollama when available (e.g. `mlx`); older servers and malformed identifiers show `unavailable`. This is server-reported metadata, not independent proof of GPU or CPU execution.
- `report --share` emits allowlisted counts/statuses/numeric fields only and omits runner identifiers. There is no automatic redaction guarantee for externally appended text.
- Recommendations are conservative memory-budget estimates only; actual fit and inference speed depend on quantization, context length, macOS overhead, and concurrent apps.
- Malformed loopback URLs are rejected with a usage error; invalid JSON and decoder-limit errors are reported as malformed responses. Model byte counts outside the unsigned 64-bit range are shown as unavailable.
- Only read-only `GET` routes (`/api/version`, `/api/tags`, `/api/ps`) are ever called.
- No automatic downloads, pulls, deletions, or daemon management.

## Development & tests

```sh
python3 -m unittest discover -s tests -v
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md), [docs/HANDOFF.md](docs/HANDOFF.md), and [LICENSE](LICENSE) (MIT).
