"""Declarative webhook registry validation and TypeScript sync CLI."""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WEBHOOKS_DIR = ROOT / "webhooks"
DEFAULT_OUT_PATH = ROOT / "control-plane" / "src" / "webhook-registry.generated.ts"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_SECRET_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_JSON_PATH_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")
_FORBIDDEN_PATH_SEGMENTS = frozenset({"__proto__", "constructor", "prototype"})
_RESERVED_SECRET_ENVS = frozenset({
    "DB", "TARGET_REPO", "FACTORY_REPO", "TARGET_DEFAULT_BRANCH", "DEPLOY_WORKFLOW_NAME", "FACTORY_REF",
    "DAILY_MODEL_CALLS", "MAX_OPEN_FACTORY_PRS", "DAILY_PAID_CAP_USD", "RUN_PAID_CAP_USD",
    "HONEYCOMB_DATASET", "FACTORY_TOKEN", "FACTORY_APP_ID", "FACTORY_APP_PRIVATE_KEY",
    "GITHUB_WEBHOOK_SECRET", "HONEYCOMB_API_KEY", "ALERT_WEBHOOK_URL",
})


def _load_sync_module() -> ModuleType:
    script_path = ROOT / "scripts" / "sync-webhooks.py"
    spec = importlib.util.spec_from_file_location("_sync_webhooks", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _validate_dotted_path(value: str, *, strict_chars: bool) -> str:
    if not value:
        raise ValueError("path must not be empty")
    if strict_chars and not _JSON_PATH_RE.fullmatch(value):
        raise ValueError(f"must match {_JSON_PATH_RE.pattern}")
    for seg in value.split("."):
        if not seg:
            raise ValueError(f"empty segment in path {value!r}")
        if seg in _FORBIDDEN_PATH_SEGMENTS:
            raise ValueError(f"forbidden path segment {seg!r}")
    return value


class WebhookAuth(BaseModel):
    """Authentication configuration for an external webhook source."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["hmac_sha256", "bearer", "header_token"]
    header: str
    secret_env: str
    signature_prefix: str = ""

    @field_validator("header")
    @classmethod
    def _check_header(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("header must be non-empty")
        return stripped

    @field_validator("secret_env")
    @classmethod
    def _check_secret_env(cls, v: str) -> str:
        if not _SECRET_ENV_RE.fullmatch(v):
            raise ValueError(f"secret_env must match {_SECRET_ENV_RE.pattern}")
        if v in _RESERVED_SECRET_ENVS:
            raise ValueError(f"secret_env {v!r} is a reserved control-plane binding")
        return v


class WebhookSource(BaseModel):
    """Declarative specification of an inbound generic webhook source."""

    model_config = ConfigDict(extra="forbid")

    name: str
    enabled: bool = False
    auth: WebhookAuth
    delivery_id_header: str | None = None
    target_agent: Literal["incident-responder"]
    subject_json_path: str
    debounce_minutes: int = Field(60, ge=0, le=1440)
    max_payload_bytes: int = Field(32768, ge=256, le=262144)
    match: dict[str, str | list[str]] = Field(default_factory=dict)

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_bool(cls, v: Any) -> bool:
        if not isinstance(v, bool):
            raise ValueError("enabled must be a boolean")
        return v

    @field_validator("debounce_minutes", "max_payload_bytes", mode="before")
    @classmethod
    def _strict_int(cls, v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("must be an integer")
        return v

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        if not _NAME_RE.fullmatch(v):
            raise ValueError(f"name must match {_NAME_RE.pattern}")
        if v == "github":
            raise ValueError("name 'github' is reserved")
        return v

    @field_validator("delivery_id_header")
    @classmethod
    def _check_delivery_id_header(cls, v: str | None) -> str | None:
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            raise ValueError("delivery_id_header must be non-empty when set")
        return stripped

    @field_validator("subject_json_path")
    @classmethod
    def _check_subject_json_path(cls, v: str) -> str:
        return _validate_dotted_path(v, strict_chars=True)

    @field_validator("match")
    @classmethod
    def _check_match(cls, v: dict[str, str | list[str]]) -> dict[str, str | list[str]]:
        for key in v:
            _validate_dotted_path(key, strict_chars=False)
        return v


def load_webhook_sources(webhooks_dir: Path | str = DEFAULT_WEBHOOKS_DIR) -> list[WebhookSource]:
    """Load, validate, and sort all ``*.yaml`` files in ``webhooks_dir``."""
    directory = Path(webhooks_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"webhooks directory not found: {directory}")

    sources: list[WebhookSource] = []
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{path}: expected YAML mapping, got {type(raw).__name__}")
        source = WebhookSource.model_validate(raw)
        if source.name != path.stem:
            raise ValueError(f"{path}: name {source.name!r} must match filename stem {path.stem!r}")
        sources.append(source)
    sources.sort(key=lambda s: s.name)
    return sources


def render_registry_ts(sources: list[WebhookSource]) -> str:
    """Render TypeScript registry using the shared renderer in ``scripts/sync-webhooks.py``."""
    mod = _load_sync_module()
    return mod.render_registry_ts([s.model_dump() for s in sources])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m factory.webhooks")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="validate webhooks/*.yaml")
    p_val.add_argument("--dir", default=str(DEFAULT_WEBHOOKS_DIR))

    p_sync = sub.add_parser("sync", help="generate or drift-check TypeScript webhook registry")
    p_sync.add_argument("--dir", default=str(DEFAULT_WEBHOOKS_DIR))
    p_sync.add_argument("--out", default=str(DEFAULT_OUT_PATH))
    p_sync.add_argument("--check", action="store_true")

    args = parser.parse_args(argv)
    try:
        sources = load_webhook_sources(Path(args.dir))
    except (FileNotFoundError, ValidationError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.cmd == "validate":
        print(f"validated {len(sources)} webhook source(s)")
        return 0

    mod = _load_sync_module()
    return mod.sync_or_check([s.model_dump() for s in sources], Path(args.out), check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
