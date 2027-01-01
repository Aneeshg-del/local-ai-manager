"""Unit tests for local-ai-manager using synthetic fixtures and loopback HTTP."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import math
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

from local_ai_manager.cli import main, render_share_report
from local_ai_manager.hardware import HardwareInfo, _run_read_only
from local_ai_manager.ollama import (
    MAX_RESPONSE_BYTES,
    InventoryResult,
    ModelEntry,
    OllamaClientError,
    RunningModel,
    RunningResult,
    ServerStatus,
    fetch_models,
    fetch_running,
    fetch_status,
    parse_ps_payload,
    parse_tags_payload,
    parse_version_payload,
    validate_loopback_base_url,
)
from local_ai_manager.recommend import compute_recommendation

FIXTURES = Path(__file__).parent / "fixtures"


def _invoke(*args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class _LoopbackServer:
    def __init__(self, handler_cls: type[BaseHTTPRequestHandler]) -> None:
        self.server = HTTPServer(("127.0.0.1", 0), handler_cls)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_LoopbackServer":
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class _FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/version":
            self._send(200, (FIXTURES / "ollama_version.json").read_bytes())
        elif self.path == "/api/tags":
            self._send(200, (FIXTURES / "ollama_tags.json").read_bytes())
        elif self.path == "/api/ps":
            self._send(200, (FIXTURES / "ollama_ps.json").read_bytes())
        else:
            self._send(404, b'{"error":"not found"}')


class _RedirectHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        self.send_response(302)
        self.send_header("Location", "https://external.example.invalid/leak")
        self.end_headers()


class _MalformedHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        body = b"{broken-json"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _OversizedHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        body = b"x" * (MAX_RESPONSE_BYTES + 16)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _SlowHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        time.sleep(0.5)
        try:
            self.send_response(200)
            self.end_headers()
        except OSError:
            return


class LoopbackValidationTests(unittest.TestCase):
    def test_accepts_loopback_http(self) -> None:
        self.assertEqual(validate_loopback_base_url("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        # Literal localhost normalizes to numeric IPv4 loopback to avoid DNS/hosts hijacking.
        self.assertEqual(validate_loopback_base_url("http://localhost:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(validate_loopback_base_url("http://[::1]:11434"), "http://[::1]:11434")

    def test_rejects_external_https_creds_query_and_paths(self) -> None:
        for bad in (
            "https://127.0.0.1:11434",
            "http://example.invalid:11434",
            "http://user:pass@127.0.0.1:11434",
            "http://127.0.0.1:11434?x=1",
            "http://127.0.0.1:11434#frag",
            "http://127.0.0.1:11434/v1",
            "",
            "http://127.0.0.1:99999",
        ):
            with self.assertRaises(OllamaClientError, msg=bad):
                validate_loopback_base_url(bad)

    def test_malformed_authorities_return_safe_errors_without_network(self) -> None:
        for bad in (
            "http://[::1",
            "http://[bad]:11434",
            "http://127.0.0.1：11434",
            "http://[::1]suffix:11434",
            "http://127.0.0.1:",
            "\x00http://127.0.0.1:11434",
            "http://127.0.0.1:11434?",
        ):
            with self.subTest(url=repr(bad)), patch("local_ai_manager.ollama.build_opener") as opener:
                with self.assertRaises(OllamaClientError) as caught:
                    validate_loopback_base_url(bad)
                self.assertEqual(caught.exception.status, "non_loopback_url")
                for command in ("doctor", "models", "running", "report"):
                    code, out, err = _invoke(command, "--base-url", bad)
                    self.assertEqual(code, 2)
                    self.assertEqual(out, "")
                    self.assertTrue(err.startswith("error: "))
                self.assertEqual(fetch_status(bad).status, "non_loopback_url")
                opener.assert_not_called()

    def test_cli_rejects_non_loopback_with_exit_2(self) -> None:
        code, _, err = _invoke("doctor", "--base-url", "https://example.invalid")
        self.assertEqual(code, 2)
        self.assertIn("loopback", err.lower())


class ParserAndRecommendTests(unittest.TestCase):
    def test_fixture_parsers(self) -> None:
        ver = parse_version_payload(json.loads((FIXTURES / "ollama_version.json").read_text(encoding="utf-8")))
        self.assertEqual(ver, ServerStatus(status="ok", version="0.5.7"))

        inv = parse_tags_payload(json.loads((FIXTURES / "ollama_tags.json").read_text(encoding="utf-8")))
        self.assertEqual(inv.status, "ok")
        self.assertEqual([m.name for m in inv.models], ["example-small:q4", "example-tiny:q4"])

        run = parse_ps_payload(json.loads((FIXTURES / "ollama_ps.json").read_text(encoding="utf-8")))
        self.assertEqual(run.status, "ok")
        self.assertEqual(run.models[0].name, "example-small:q4")
        self.assertEqual(run.models[0].runner, "mlx")

    def test_runner_optional_and_bounded(self) -> None:
        for raw, expected in (
            ("mlx", "mlx"), ("future-runner_2.0", "future-runner_2.0"),
            (None, None), (123, None), (True, None), ("", None),
            ("mlx\nINJECTED", None), ("mlx\n", None),
            ("/private/path", None), ("https://example.invalid", None),
            ("a" * 41, None), ("\x1b[31m", None), ("m\u202elx", None),
        ):
            with self.subTest(raw=raw):
                result = parse_ps_payload({"models": [{"name": "synthetic", "runner": raw}]})
                self.assertEqual(result.status, "ok")
                self.assertEqual(result.models[0].runner, expected)
        old = parse_ps_payload({"models": [{"name": "synthetic"}]})
        self.assertIsNone(old.models[0].runner)

    def test_malformed_payloads_fail_safely(self) -> None:
        self.assertEqual(parse_version_payload([]).status, "malformed_response")
        self.assertEqual(parse_version_payload({"version": "SECRET_TEXT"}).version, None)
        self.assertEqual(parse_version_payload({"version": "0.5.7\n"}).version, None)
        self.assertEqual(parse_version_payload({"version": "0.5.7\nINJECTED"}).version, None)
        self.assertEqual(parse_tags_payload({"models": "bad"}).status, "malformed_response")
        self.assertEqual(parse_tags_payload({"models": [{}]}).status, "malformed_response")
        self.assertEqual(parse_ps_payload({"models": [{"name": 123}]}).status, "malformed_response")

    def test_out_of_range_byte_counts_are_unavailable(self) -> None:
        for size in (2**64, 10**400, -1, True, "1024"):
            with self.subTest(size=size):
                payload = {"models": [{"name": "synthetic", "size": size, "size_vram": size}]}
                inv = parse_tags_payload(payload)
                run = parse_ps_payload(payload)
                self.assertIsNone(inv.models[0].size_bytes)
                self.assertIsNone(run.models[0].size_bytes)
                self.assertIsNone(run.models[0].size_vram_bytes)
                with patch("local_ai_manager.cli.fetch_models", return_value=inv):
                    code, out, err = _invoke("models")
                    self.assertEqual(code, 0, err)
                    self.assertIn("unavailable", out)
        valid = parse_tags_payload({"models": [{"name": "synthetic", "size": 2**64 - 1}]})
        self.assertEqual(valid.models[0].size_bytes, 2**64 - 1)

    def test_recommendations_are_conservative(self) -> None:
        r8 = compute_recommendation(8.0, 40.0)
        self.assertEqual(r8.tier, "constrained_8gb")
        self.assertEqual(r8.storage_status, "headroom_25gib_plus")
        self.assertIn("not a guarantee", r8.caveat.lower())

        r16 = compute_recommendation(16.0, 8.0)
        self.assertEqual(r16.tier, "moderate_16gb")
        self.assertEqual(r16.storage_status, "low_under_10gib")

        r24 = compute_recommendation(24.0, 20.0)
        self.assertEqual(r24.tier, "comfortable_24_32gb")
        self.assertEqual(r24.storage_status, "modest_10_25gib")

        r_unk = compute_recommendation(None, None)
        self.assertEqual(r_unk.tier, "unavailable")
        self.assertEqual(r_unk.storage_status, "unavailable")

        for bad_val in (math.nan, math.inf, -math.inf, -1.0, 0.0):
            rec = compute_recommendation(bad_val, bad_val)
            self.assertEqual(rec.tier, "unavailable", repr(bad_val))
            self.assertEqual(rec.storage_status, "unavailable" if bad_val != 0.0 else "low_under_10gib", repr(bad_val))


class LoopbackClientAndCLITests(unittest.TestCase):
    def test_live_loopback_fixtures_end_to_end(self) -> None:
        with _LoopbackServer(_FixtureHandler) as srv:
            code_d, out_d, err_d = _invoke("doctor", "--base-url", srv.url)
            self.assertEqual(code_d, 0, err_d)
            self.assertIn("Ollama loopback status: ok", out_d)
            self.assertIn("Ollama version: 0.5.7", out_d)

            code_m, out_m, err_m = _invoke("models", "--base-url", srv.url)
            self.assertEqual(code_m, 0, err_m)
            self.assertIn("example-small:q4: 2.00 GiB [3B, Q4_K_M]", out_m)
            self.assertIn("Total reported size: 3.00 GiB", out_m)

            code_r, out_r, err_r = _invoke("running", "--base-url", srv.url)
            self.assertEqual(code_r, 0, err_r)
            self.assertIn("example-small:q4: size=2.00 GiB, vram=1.80 GiB, runner=mlx", out_r)

            code_rep, out_rep, err_rep = _invoke("report", "--share", "--base-url", srv.url)
            self.assertEqual(code_rep, 0, err_rep)
            self.assertIn("installed_model_count: 2", out_rep)
            self.assertIn("running_model_count: 1", out_rep)
            self.assertIn("ollama_version: 0.5.7", out_rep)
            # Share mode omits model names for privacy.
            self.assertNotIn("example-small:q4", out_rep)
            self.assertNotIn("runner", out_rep)
            self.assertNotIn("mlx", out_rep)

    def test_running_cli_missing_runner(self) -> None:
        for raw in ({}, {"runner": "bad\nINJECTED"}):
            payload = {"models": [{"name": "synthetic", **raw}]}
            with patch("local_ai_manager.cli.fetch_running", return_value=parse_ps_payload(payload)):
                code, out, err = _invoke("running")
                self.assertEqual(code, 0, err)
                self.assertIn("runner=unavailable", out)
                self.assertNotIn("INJECTED", out)

    def test_json_decoder_limits_return_malformed_response(self) -> None:
        class DecoderLimitHandler(_FixtureHandler):
            def do_GET(self) -> None:
                body = b"9" * 5000 if self.path == "/api/version" else b"[" * 20000 + b"]" * 20000
                self._send(200, body)

        with _LoopbackServer(DecoderLimitHandler) as srv:
            self.assertEqual(fetch_status(srv.url).status, "malformed_response")
            self.assertEqual(fetch_models(srv.url).status, "malformed_response")
            self.assertEqual(fetch_running(srv.url).status, "malformed_response")

    def test_blocks_redirects(self) -> None:
        with _LoopbackServer(_RedirectHandler) as srv:
            self.assertEqual(fetch_status(srv.url).status, "redirect_blocked")
            self.assertEqual(fetch_models(srv.url).status, "redirect_blocked")
            self.assertEqual(fetch_running(srv.url).status, "redirect_blocked")

    def test_handles_malformed_oversized_timeout_and_stopped(self) -> None:
        with _LoopbackServer(_MalformedHandler) as srv:
            self.assertEqual(fetch_status(srv.url).status, "malformed_response")
        with _LoopbackServer(_OversizedHandler) as srv:
            self.assertEqual(fetch_models(srv.url).status, "oversized_response")
        with _LoopbackServer(_SlowHandler) as srv:
            self.assertEqual(fetch_status(srv.url, timeout=0.1).status, "timeout")
        # Allocate and close a port so nothing listens on it.
        with _LoopbackServer(_FixtureHandler) as srv:
            dead_url = srv.url
        self.assertEqual(fetch_status(dead_url, timeout=0.5).status, "stopped")
        code_m, out_m, _ = _invoke("models", "--base-url", dead_url, "--timeout", "0.5")
        self.assertEqual(code_m, 1)
        self.assertIn("status: stopped", out_m)

    def test_share_report_excludes_private_data_and_handles_missing_hw(self) -> None:
        hw = HardwareInfo(
            os_name="macOS",
            os_version=None,
            architecture="arm64",
            physical_memory_bytes=None,
            storage_total_bytes=None,
            storage_available_bytes=None,
            ollama_binary_present=False,
        )
        inv = InventoryResult(status="ok", models=(ModelEntry(name="PRIVATE_MODEL_SECRET", size_bytes=123),))
        run = RunningResult(status="ok", models=(RunningModel(name="PRIVATE_RUN_SECRET", size_bytes=123, size_vram_bytes=100, runner="PRIVATE_RUNNER_SECRET"),))
        out = render_share_report(hw, ServerStatus(status="ok", version="0.5.7"), inv, run)
        self.assertIn("os_version: unavailable", out)
        self.assertIn("physical_memory_gib: unavailable", out)
        self.assertIn("recommend_tier: unavailable", out)
        self.assertIn("installed_model_count: 1", out)
        self.assertNotIn("PRIVATE_MODEL_SECRET", out)
        self.assertNotIn("PRIVATE_RUN_SECRET", out)
        self.assertNotIn("PRIVATE_RUNNER_SECRET", out)
        self.assertNotIn("runner", out)

    def test_recommend_cli_synthetic_override(self) -> None:
        code, out, err = _invoke("recommend", "--ram-gib", "8", "--storage-gib", "6")
        self.assertEqual(code, 0, err)
        self.assertIn("Tier: constrained_8gb", out)
        self.assertIn("Storage status: low_under_10gib", out)

        for flag, bad in (
            ("--ram-gib", "nan"),
            ("--ram-gib", "inf"),
            ("--ram-gib", "-inf"),
            ("--ram-gib", "-8"),
            ("--ram-gib", "0"),
            ("--storage-gib", "nan"),
            ("--storage-gib", "inf"),
            ("--storage-gib", "-1"),
        ):
            bad_code, _, bad_err = _invoke("recommend", f"{flag}={bad}")
            self.assertEqual(bad_code, 2, f"{flag}={bad}")
            self.assertIn("finite", bad_err.lower())

    def test_share_report_final_boundary_blocks_adversarial_inputs(self) -> None:
        adv_hw = HardwareInfo(
            os_name="macOS\nINJECTED=1",
            os_version="/Users/PRIVATE_USER/secret",
            architecture="MY_HOSTNAME.local",
            physical_memory_bytes=None,
            storage_total_bytes=None,
            storage_available_bytes=None,
            ollama_binary_present=False,
        )
        # Adversarial server status & version containing UUID/newline/path.
        adv_server = ServerStatus(status="ERROR_UUID_DEAD-BEEF\nleak", version="1.0\nSECRET")
        adv_inv = InventoryResult(status="bad_status\nleak", models=())
        adv_run = RunningResult(status="ok", models=(RunningModel(name="PRIVATE_NAME", size_bytes=None, size_vram_bytes=None),))
        out = render_share_report(adv_hw, adv_server, adv_inv, adv_run)
        self.assertIn("os_name: unknown", out)
        self.assertIn("os_version: unavailable", out)
        self.assertIn("architecture: unavailable", out)
        self.assertIn("ollama_server_status: unavailable", out)
        self.assertIn("ollama_version: unavailable", out)
        self.assertIn("installed_model_count: unavailable", out)
        self.assertIn("running_models_vram_gib: unavailable", out)
        for sentinel in ("INJECTED=1", "PRIVATE_USER", "MY_HOSTNAME", "DEAD-BEEF", "SECRET", "PRIVATE_NAME"):
            self.assertNotIn(sentinel, out)
        for token in ("nan", "inf"):
            self.assertNotIn(f": {token}", out.lower())

    def test_share_report_rejects_trailing_newline_versions(self) -> None:
        for bad_os, bad_ollama in (
            ("15.2\n", "0.5.7\n"),
            ("15.2\nINJECTED", "0.5.7\nINJECTED"),
        ):
            hw = HardwareInfo("macOS", bad_os, "arm64", None, None, None, False)
            srv = ServerStatus(status="ok", version=bad_ollama)
            out = render_share_report(hw, srv, InventoryResult(status="ok"), RunningResult(status="ok"))
            self.assertIn("os_version: unavailable\n", out)
            self.assertIn("ollama_version: unavailable\n", out)
            self.assertNotIn("INJECTED", out)
            self.assertNotIn("15.2\n", out)
            self.assertNotIn("0.5.7\n", out)

    def test_run_read_only_caps_stdout(self) -> None:
        result = _run_read_only([sys.executable, "-c", "print('A' * 100)"], timeout=2.0, max_bytes=32)
        self.assertIsNone(result)
        ok_res = _run_read_only([sys.executable, "-c", "print('15.2.1')"], timeout=2.0, max_bytes=32)
        self.assertEqual(ok_res, "15.2.1")

    def test_run_read_only_enforces_wall_clock_timeout_and_reaps(self) -> None:
        start = time.monotonic()
        result = _run_read_only(
            [sys.executable, "-c", "import sys, time; print('15.2.1', flush=True); time.sleep(5.0)"],
            timeout=0.3,
            max_bytes=32,
        )
        elapsed = time.monotonic() - start
        self.assertIsNone(result)
        self.assertLess(elapsed, 1.5)

    def test_doctor_with_unavailable_hw_still_succeeds(self) -> None:
        hw = HardwareInfo("macOS", None, None, None, None, None, False)
        with patch("local_ai_manager.cli.collect_hardware", return_value=hw):
            with _LoopbackServer(_FixtureHandler) as srv:
                code, out, err = _invoke("doctor", "--base-url", srv.url)
        self.assertEqual(code, 0, err)
        self.assertIn("Physical memory: unavailable", out)
        self.assertIn("Ollama binary present: no", out)


if __name__ == "__main__":
    unittest.main()
