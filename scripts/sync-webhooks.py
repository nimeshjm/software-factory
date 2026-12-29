#!/usr/bin/env python3
"""Validate webhooks/*.yaml and sync control-plane/src/webhook-registry.generated.ts.

Pure Python stdlib: uses PyYAML when importable, else falls back to ``yq -o=json '.'``.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WEBHOOKS_DIR = ROOT / "webhooks"
DEFAULT_OUT_PATH = ROOT / "control-plane" / "src" / "webhook-registry.generated.ts"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SECRET_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
JSON_PATH_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")
FORBIDDEN_PATH_SEGMENTS = frozenset({"__proto__", "constructor", "prototype"})
RESERVED_SECRET_ENVS = frozenset({
    "DB", "TARGET_REPO", "FACTORY_REPO", "TARGET_DEFAULT_BRANCH", "DEPLOY_WORKFLOW_NAME", "FACTORY_REF",
    "DAILY_MODEL_CALLS", "MAX_OPEN_FACTORY_PRS", "DAILY_PAID_CAP_USD", "RUN_PAID_CAP_USD",
    "HONEYCOMB_DATASET", "FACTORY_TOKEN", "FACTORY_APP_ID", "FACTORY_APP_PRIVATE_KEY",
    "GITHUB_WEBHOOK_SECRET", "HONEYCOMB_API_KEY", "ALERT_WEBHOOK_URL",
})
AUTH_MODES = frozenset({"hmac_sha256", "bearer", "header_token"})
TARGET_AGENTS = frozenset({"incident-responder"})

AUTH_KEYS = frozenset({"mode", "header", "secret_env", "signature_prefix"})
SOURCE_KEYS = frozenset(
    {
        "name",
        "enabled",
        "auth",
        "delivery_id_header",
        "target_agent",
        "subject_json_path",
        "debounce_minutes",
        "max_payload_bytes",
        "match",
    }
)


class WebhookValidationError(ValueError):
    """Raised when a declarative webhook YAML file violates the schema."""


def load_yaml_file(path: Path) -> Any:
    """Load YAML using PyYAML if available, otherwise ``yq -o=json``."""
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        yaml = None

    if yaml is not None:
        try:
            return yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as exc:  # pragma: no cover - surfaced as validation error
            raise WebhookValidationError(f"{path}: invalid YAML: {exc}") from exc

    try:
        proc = subprocess.run(
            ["yq", "-o=json", ".", str(path)],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise WebhookValidationError(
            f"{path}: neither PyYAML nor 'yq' is available to parse YAML"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise WebhookValidationError(f"{path}: yq failed: {detail}") from exc

    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise WebhookValidationError(f"{path}: yq returned invalid JSON: {exc}") from exc


def _require_str(val: Any, field: str) -> str:
    if not isinstance(val, str):
        raise WebhookValidationError(f"{field}: expected string, got {type(val).__name__}")
    return val


def _require_int(val: Any, field: str, ge: int, le: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise WebhookValidationError(f"{field}: expected int, got {type(val).__name__}")
    if val < ge or val > le:
        raise WebhookValidationError(f"{field}: {val} must be between {ge} and {le}")
    return val


def _validate_dotted_path(path_str: str, field: str, *, strict_chars: bool) -> str:
    if not path_str:
        raise WebhookValidationError(f"{field}: must not be empty")
    if strict_chars and not JSON_PATH_RE.fullmatch(path_str):
        raise WebhookValidationError(
            f"{field}: {path_str!r} must match {JSON_PATH_RE.pattern}"
        )
    parts = path_str.split(".")
    for seg in parts:
        if not seg:
            raise WebhookValidationError(f"{field}: empty segment in {path_str!r}")
        if seg in FORBIDDEN_PATH_SEGMENTS:
            raise WebhookValidationError(f"{field}: forbidden path segment {seg!r}")
    return path_str


def validate_source_dict(raw: Any, *, expected_stem: str | None = None) -> dict[str, Any]:
    """Validate and normalize a raw webhook source dict identically to ``WebhookSource``."""
    if not isinstance(raw, dict):
        raise WebhookValidationError(f"root: expected mapping, got {type(raw).__name__}")

    extra = sorted(set(raw.keys()) - SOURCE_KEYS)
    if extra:
        raise WebhookValidationError(f"unknown fields not permitted: {extra}")

    if "name" not in raw:
        raise WebhookValidationError("name: field required")
    name = _require_str(raw["name"], "name")
    if not NAME_RE.fullmatch(name):
        raise WebhookValidationError(f"name: {name!r} must match {NAME_RE.pattern}")
    if name == "github":
        raise WebhookValidationError("name: 'github' is reserved")
    if expected_stem is not None and name != expected_stem:
        raise WebhookValidationError(
            f"name: {name!r} must match filename stem {expected_stem!r}"
        )

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise WebhookValidationError(f"enabled: expected bool, got {type(enabled).__name__}")

    if "auth" not in raw:
        raise WebhookValidationError("auth: field required")
    raw_auth = raw["auth"]
    if not isinstance(raw_auth, dict):
        raise WebhookValidationError(f"auth: expected mapping, got {type(raw_auth).__name__}")
    auth_extra = sorted(set(raw_auth.keys()) - AUTH_KEYS)
    if auth_extra:
        raise WebhookValidationError(f"auth: unknown fields not permitted: {auth_extra}")

    if "mode" not in raw_auth:
        raise WebhookValidationError("auth.mode: field required")
    mode = _require_str(raw_auth["mode"], "auth.mode")
    if mode not in AUTH_MODES:
        raise WebhookValidationError(f"auth.mode: {mode!r} must be one of {sorted(AUTH_MODES)}")

    if "header" not in raw_auth:
        raise WebhookValidationError("auth.header: field required")
    header = _require_str(raw_auth["header"], "auth.header").strip()
    if not header:
        raise WebhookValidationError("auth.header: must be non-empty")

    if "secret_env" not in raw_auth:
        raise WebhookValidationError("auth.secret_env: field required")
    secret_env = _require_str(raw_auth["secret_env"], "auth.secret_env")
    if not SECRET_ENV_RE.fullmatch(secret_env):
        raise WebhookValidationError(
            f"auth.secret_env: {secret_env!r} must match {SECRET_ENV_RE.pattern}"
        )
    if secret_env in RESERVED_SECRET_ENVS:
        raise WebhookValidationError(
            f"auth.secret_env: {secret_env!r} is a reserved control-plane binding"
        )

    sig_prefix = raw_auth.get("signature_prefix", "")
    signature_prefix = _require_str(sig_prefix, "auth.signature_prefix")

    delivery_id_header = raw.get("delivery_id_header", None)
    if delivery_id_header is not None:
        delivery_id_header = _require_str(delivery_id_header, "delivery_id_header").strip()
        if not delivery_id_header:
            raise WebhookValidationError("delivery_id_header: must not be empty when set")

    if "target_agent" not in raw:
        raise WebhookValidationError("target_agent: field required")
    target_agent = _require_str(raw["target_agent"], "target_agent")
    if target_agent not in TARGET_AGENTS:
        raise WebhookValidationError(
            f"target_agent: {target_agent!r} must be one of {sorted(TARGET_AGENTS)}"
        )

    if "subject_json_path" not in raw:
        raise WebhookValidationError("subject_json_path: field required")
    subject_json_path = _validate_dotted_path(
        _require_str(raw["subject_json_path"], "subject_json_path"),
        "subject_json_path",
        strict_chars=True,
    )

    debounce_minutes = _require_int(raw.get("debounce_minutes", 60), "debounce_minutes", 0, 1440)
    max_payload_bytes = _require_int(
        raw.get("max_payload_bytes", 32768), "max_payload_bytes", 256, 262144
    )

    raw_match = raw.get("match", {})
    if not isinstance(raw_match, dict):
        raise WebhookValidationError(f"match: expected mapping, got {type(raw_match).__name__}")
    match: dict[str, str | list[str]] = {}
    for k, v in raw_match.items():
        key = _validate_dotted_path(_require_str(k, "match key"), "match key", strict_chars=False)
        if isinstance(v, str):
            match[key] = v
        elif isinstance(v, list):
            items: list[str] = []
            for idx, item in enumerate(v):
                items.append(_require_str(item, f"match[{key!r}][{idx}]"))
            match[key] = items
        else:
            raise WebhookValidationError(
                f"match[{key!r}]: expected string or list of strings, got {type(v).__name__}"
            )

    return {
        "name": name,
        "enabled": enabled,
        "auth": {
            "mode": mode,
            "header": header,
            "secret_env": secret_env,
            "signature_prefix": signature_prefix,
        },
        "delivery_id_header": delivery_id_header,
        "target_agent": target_agent,
        "subject_json_path": subject_json_path,
        "debounce_minutes": debounce_minutes,
        "max_payload_bytes": max_payload_bytes,
        "match": match,
    }


def load_sources_stdlib(webhooks_dir: Path) -> list[dict[str, Any]]:
    """Load, validate, and name-sort all ``*.yaml`` files in ``webhooks_dir``."""
    if not webhooks_dir.is_dir():
        raise WebhookValidationError(f"webhooks directory not found: {webhooks_dir}")
    sources: list[dict[str, Any]] = []
    for path in sorted(webhooks_dir.glob("*.yaml")):
        raw = load_yaml_file(path)
        try:
            sources.append(validate_source_dict(raw, expected_stem=path.stem))
        except WebhookValidationError as exc:
            raise WebhookValidationError(f"{path}: {exc}") from exc
    sources.sort(key=lambda item: item["name"])
    return sources


def render_registry_ts(sources: list[dict[str, Any]]) -> str:
    """Render deterministic TypeScript registry module for the control plane."""
    ordered = sorted(sources, key=lambda item: item["name"])
    payload = json.dumps(ordered, indent=2, sort_keys=True)
    return (
        "// GENERATED by scripts/sync-webhooks.py — do not edit manually.\n"
        'import type { WebhookSourceConfig } from "./generic-webhooks";\n\n'
        f"export const WEBHOOK_SOURCES: WebhookSourceConfig[] = {payload};\n"
    )


def sync_or_check(sources: list[dict[str, Any]], out_path: Path, *, check: bool) -> int:
    """Write ``out_path`` or verify it matches the rendered registry (with diff on drift)."""
    expected = render_registry_ts(sources)
    if check:
        if not out_path.is_file():
            print(
                f"ERROR: {out_path} is missing; run 'python3 scripts/sync-webhooks.py'",
                file=sys.stderr,
            )
            return 1
        actual = out_path.read_text(encoding="utf-8")
        if actual != expected:
            diff = "".join(
                difflib.unified_diff(
                    actual.splitlines(keepends=True),
                    expected.splitlines(keepends=True),
                    fromfile=str(out_path),
                    tofile="expected",
                )
            )
            print(
                f"ERROR: {out_path} is out of date; run 'python3 scripts/sync-webhooks.py'\n{diff}",
                file=sys.stderr,
            )
            return 1
        return 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(expected, encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and sync declarative webhook registry.")
    parser.add_argument("--dir", default=str(DEFAULT_WEBHOOKS_DIR), help="webhooks YAML directory")
    parser.add_argument("--out", default=str(DEFAULT_OUT_PATH), help="generated TS registry path")
    parser.add_argument("--check", action="store_true", help="exit 1 if output is missing or stale")
    args = parser.parse_args(argv)

    try:
        sources = load_sources_stdlib(Path(args.dir))
    except WebhookValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return sync_or_check(sources, Path(args.out), check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
