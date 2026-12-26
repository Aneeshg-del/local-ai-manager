# Contributing

Keep `local-ai-manager` read-only, standard-library-only, and strictly loopback-only.

## Rules

1. Branch from `main` for independent tasks.
2. Add synthetic fixtures and `unittest` cases for behavior changes; never commit real user data, private model names, keys, or personal paths.
3. Run `python3 -m unittest discover -s tests -v` before opening a pull request.
4. Do not add network calls outside loopback, paid APIs, telemetry, downloads, deletions, or automatic setting changes.
5. Do not merge PRs or publish releases without maintainer approval.

Contributions are submitted under the MIT License ([LICENSE](LICENSE)).
