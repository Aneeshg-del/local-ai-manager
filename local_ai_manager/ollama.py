"""Loopback-only, read-only Ollama HTTP client using Python's standard library."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_SECONDS = 3.0
MAX_TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB cap protects low-RAM Macs.

_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LOOPBACK_AUTHORITY_RE = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", re.ASCII | re.IGNORECASE)
_MAX_BYTE_COUNT = 2**64 - 1
_SAFE_RUNNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
_SAFE_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,3}(?:-[A-Za-z0-9._-]+)?$")


class OllamaClientError(RuntimeError):
    """Typed client error carrying a fixed safe status code."""

    def __init__(self, status: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise OllamaClientError("redirect_blocked", "Refusing HTTP redirect from Ollama endpoint.")


@dataclass(frozen=True)
class ModelEntry:
    name: str
    size_bytes: int | None
    parameter_size: str | None = None
    quantization_level: str | None = None


@dataclass(frozen=True)
class RunningModel:
    name: str
    size_bytes: int | None
    size_vram_bytes: int | None
    runner: str | None = None


@dataclass(frozen=True)
class ServerStatus:
    status: str
    version: str | None = None


@dataclass(frozen=True)
class InventoryResult:
    status: str
    models: tuple[ModelEntry, ...] = ()


@dataclass(frozen=True)
class RunningResult:
    status: str
    models: tuple[RunningModel, ...] = ()


def validate_loopback_base_url(base_url: str) -> str:
    """Validate that base_url points strictly to a local loopback HTTP origin."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise OllamaClientError("non_loopback_url", "Base URL must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in base_url):
        raise OllamaClientError("non_loopback_url", "Base URL must not contain whitespace or control characters.")
    try:
        parsed = urlsplit(base_url)
    except ValueError as exc:
        raise OllamaClientError("non_loopback_url", "Malformed loopback base URL.") from exc
    if parsed.scheme != "http":
        raise OllamaClientError("non_loopback_url", "Only http:// loopback URLs are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise OllamaClientError("non_loopback_url", "Credentials in base URL are not allowed.")
    if "?" in base_url or "#" in base_url:
        raise OllamaClientError("non_loopback_url", "Query strings and fragments are not allowed.")
    if parsed.path not in ("", "/"):
        raise OllamaClientError("non_loopback_url", "Base URL must not include a path.")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        raise OllamaClientError(
            "non_loopback_url",
            "Only loopback hosts (127.0.0.1, localhost, ::1) are allowed.",
        )
    if not _LOOPBACK_AUTHORITY_RE.fullmatch(parsed.netloc):
        raise OllamaClientError("non_loopback_url", "Malformed loopback authority.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise OllamaClientError("non_loopback_url", "Invalid port number.") from exc
    if port is None:
        port = 11434
    if not (1 <= port <= 65535):
        raise OllamaClientError("non_loopback_url", "Port must be between 1 and 65535.")
    # Normalize literal 'localhost' to numeric IPv4 loopback to avoid DNS/hosts hijacking.
    if host == "localhost":
        display_host = "127.0.0.1"
    elif ":" in host:
        display_host = f"[{host}]"
    else:
        display_host = host
    return f"http://{display_host}:{port}"


def _clean_text(value: Any, max_len: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch if ch.isprintable() and ch not in "\r\n\t" else "?" for ch in value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _clean_uint(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value <= _MAX_BYTE_COUNT:
        return value
    return None


def _get_json(base_url: str, route: str, timeout: float) -> Any:
    if not (0.1 <= timeout <= MAX_TIMEOUT_SECONDS):
        raise OllamaClientError("invalid_timeout", f"Timeout must be between 0.1 and {MAX_TIMEOUT_SECONDS} seconds.")
    origin = validate_loopback_base_url(base_url)
    url = f"{origin}{route}"
    opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
    request = Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise OllamaClientError("http_error", f"Unexpected HTTP status {status}.")
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except OllamaClientError:
        raise
    except HTTPError as exc:
        if 300 <= exc.code < 400:
            raise OllamaClientError("redirect_blocked", "Refusing HTTP redirect from Ollama endpoint.") from exc
        raise OllamaClientError("http_error", f"Ollama returned HTTP {exc.code}.") from exc
    except (socket.timeout, TimeoutError) as exc:
        raise OllamaClientError("timeout", "Loopback Ollama request timed out.") from exc
    except URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise OllamaClientError("timeout", "Loopback Ollama request timed out.") from exc
        raise OllamaClientError("stopped", "Local Ollama server is not reachable on loopback.") from exc
    except OSError as exc:
        raise OllamaClientError("stopped", "Local Ollama server is not reachable on loopback.") from exc

    if len(data) > MAX_RESPONSE_BYTES:
        raise OllamaClientError("oversized_response", "Response exceeded 1 MiB safety limit.")
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise OllamaClientError("malformed_response", "Ollama returned invalid JSON.") from exc


def parse_version_payload(payload: Any) -> ServerStatus:
    if not isinstance(payload, dict):
        return ServerStatus(status="malformed_response")
    raw_ver = payload.get("version")
    version = raw_ver if isinstance(raw_ver, str) and _SAFE_VERSION_RE.fullmatch(raw_ver) else None
    return ServerStatus(status="ok", version=version)


def parse_tags_payload(payload: Any) -> InventoryResult:
    if not isinstance(payload, dict):
        return InventoryResult(status="malformed_response")
    raw_models = payload.get("models")
    if not isinstance(raw_models, list):
        return InventoryResult(status="malformed_response")
    parsed: list[ModelEntry] = []
    for item in raw_models:
        if not isinstance(item, dict):
            return InventoryResult(status="malformed_response")
        name = _clean_text(item.get("name"))
        if name is None:
            return InventoryResult(status="malformed_response")
        details = item.get("details") if isinstance(item.get("details"), dict) else {}
        parsed.append(
            ModelEntry(
                name=name,
                size_bytes=_clean_uint(item.get("size")),
                parameter_size=_clean_text(details.get("parameter_size"), 40),
                quantization_level=_clean_text(details.get("quantization_level"), 40),
            )
        )
    parsed.sort(key=lambda entry: entry.name.casefold())
    return InventoryResult(status="ok", models=tuple(parsed))


def _parse_runner(value: Any) -> str | None:
    """Accept bounded runner identifiers only; never echo arbitrary server text."""
    return value if isinstance(value, str) and _SAFE_RUNNER_RE.fullmatch(value) else None


def parse_ps_payload(payload: Any) -> RunningResult:
    if not isinstance(payload, dict):
        return RunningResult(status="malformed_response")
    raw_models = payload.get("models")
    if not isinstance(raw_models, list):
        return RunningResult(status="malformed_response")
    parsed: list[RunningModel] = []
    for item in raw_models:
        if not isinstance(item, dict):
            return RunningResult(status="malformed_response")
        name = _clean_text(item.get("name"))
        if name is None:
            return RunningResult(status="malformed_response")
        parsed.append(
            RunningModel(
                name=name,
                size_bytes=_clean_uint(item.get("size")),
                size_vram_bytes=_clean_uint(item.get("size_vram")),
                runner=_parse_runner(item.get("runner")),
            )
        )
    parsed.sort(key=lambda entry: entry.name.casefold())
    return RunningResult(status="ok", models=tuple(parsed))


def fetch_status(base_url: str = DEFAULT_BASE_URL, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> ServerStatus:
    try:
        payload = _get_json(base_url, "/api/version", timeout)
    except OllamaClientError as exc:
        return ServerStatus(status=exc.status)
    return parse_version_payload(payload)


def fetch_models(base_url: str = DEFAULT_BASE_URL, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> InventoryResult:
    try:
        payload = _get_json(base_url, "/api/tags", timeout)
    except OllamaClientError as exc:
        return InventoryResult(status=exc.status)
    return parse_tags_payload(payload)


def fetch_running(base_url: str = DEFAULT_BASE_URL, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> RunningResult:
    try:
        payload = _get_json(base_url, "/api/ps", timeout)
    except OllamaClientError as exc:
        return RunningResult(status=exc.status)
    return parse_ps_payload(payload)
