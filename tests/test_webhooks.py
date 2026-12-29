"""Unit tests for declarative webhook registry validation and TypeScript sync."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from factory.webhooks import (
    WebhookAuth,
    WebhookSource,
    load_webhook_sources,
    main as webhooks_main,
)

ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = ROOT / "scripts" / "sync-webhooks.py"


def _load_sync_script():
    spec = importlib.util.spec_from_file_location("sync_webhooks_mod", SYNC_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _valid_source(name: str = "pagerduty", **overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "name": name,
        "auth": {
            "mode": "hmac_sha256",
            "header": "X-PagerDuty-Signature",
            "secret_env": "PAGERDUTY_WEBHOOK_SECRET",
            "signature_prefix": "v1=",
        },
        "target_agent": "incident-responder",
        "subject_json_path": "event.data.id",
    }
    data.update(overrides)
    return data


def test_repo_webhooks_directory_validates_and_is_synced() -> None:
    sources = load_webhook_sources(ROOT / "webhooks")
    names = [s.name for s in sources]
    assert "honeycomb-trigger" in names
    hc = next(s for s in sources if s.name == "honeycomb-trigger")
    assert hc.enabled is False
    assert hc.auth.mode == "header_token"
    assert hc.auth.header == "X-Honeycomb-Webhook-Token"
    assert hc.auth.secret_env == "HONEYCOMB_WEBHOOK_SECRET"
    assert hc.target_agent == "incident-responder"
    assert hc.subject_json_path == "trigger.id"
    assert hc.match == {"status": "TRIGGERED"}

    assert webhooks_main(["validate", "--dir", str(ROOT / "webhooks")]) == 0
    assert (
        webhooks_main(
            [
                "sync",
                "--dir",
                str(ROOT / "webhooks"),
                "--out",
                str(ROOT / "control-plane" / "src" / "webhook-registry.generated.ts"),
                "--check",
            ]
        )
        == 0
    )


def test_valid_defaults_and_whitespace_stripping() -> None:
    src = WebhookSource.model_validate(
        {
            "name": "alert-1",
            "auth": {
                "mode": "bearer",
                "header": "  Authorization  ",
                "secret_env": "ALERT_TOKEN",
            },
            "target_agent": "incident-responder",
            "subject_json_path": "alert.id",
        }
    )
    assert src.enabled is False
    assert src.auth.header == "Authorization"
    assert src.auth.signature_prefix == ""
    assert src.delivery_id_header is None
    assert src.debounce_minutes == 60
    assert src.max_payload_bytes == 32768
    assert src.match == {}


@pytest.mark.parametrize(
    "bad_name",
    ["github", "UpperCase", "bad_name", "-leading", "", "a" * 65],
)
def test_invalid_source_name_rejected(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        WebhookSource.model_validate(_valid_source(name=bad_name))


@pytest.mark.parametrize(
    "bad_secret",
    ["lowercase", "A", "1ABC", "BAD-ENV", "A" * 65, ""],
)
def test_invalid_secret_env_rejected(bad_secret: str) -> None:
    with pytest.raises(ValidationError):
        WebhookAuth(mode="header_token", header="X-Token", secret_env=bad_secret)


def test_invalid_auth_mode_header_and_extra_keys_rejected() -> None:
    with pytest.raises(ValidationError):
        WebhookAuth(mode="oauth2", header="Authorization", secret_env="MY_SECRET")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        WebhookAuth(mode="bearer", header="   ", secret_env="MY_SECRET")

    with pytest.raises(ValidationError):
        WebhookAuth(
            mode="bearer",
            header="Authorization",
            secret_env="MY_SECRET",
            extra_field="nope",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        WebhookSource.model_validate(_valid_source(unknown_field=123))


@pytest.mark.parametrize(
    "bad_path",
    ["", ".foo", "foo.", "a..b", "a.*.b", "__proto__.x", "a.constructor.b", "prototype"],
)
def test_invalid_subject_json_path_rejected(bad_path: str) -> None:
    with pytest.raises(ValidationError):
        WebhookSource.model_validate(_valid_source(subject_json_path=bad_path))


@pytest.mark.parametrize("bad_match_key", ["__proto__.x", "a.constructor", "prototype.y", "a..b"])
def test_invalid_match_key_rejected(bad_match_key: str) -> None:
    with pytest.raises(ValidationError):
        WebhookSource.model_validate(_valid_source(match={bad_match_key: "val"}))


def test_filename_stem_mismatch_rejected(tmp_path: Path) -> None:
    (tmp_path / "wrong-stem.yaml").write_text(
        yaml.safe_dump(_valid_source(name="pagerduty")), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="must match filename stem"):
        load_webhook_sources(tmp_path)

    sync_mod = _load_sync_script()
    with pytest.raises(sync_mod.WebhookValidationError, match="must match filename stem"):
        sync_mod.load_sources_stdlib(tmp_path)


def test_sync_and_drift_detection_identical_across_clis(tmp_path: Path) -> None:
    wh_dir = tmp_path / "webhooks"
    wh_dir.mkdir()
    (wh_dir / "zeta.yaml").write_text(
        yaml.safe_dump(_valid_source(name="zeta", enabled=True, match={"env": ["prod", "staging"]})),
        encoding="utf-8",
    )
    (wh_dir / "alpha.yaml").write_text(
        yaml.safe_dump(_valid_source(name="alpha")), encoding="utf-8"
    )

    out_py = tmp_path / "out_py.ts"
    out_cli = tmp_path / "out_cli.ts"

    # Missing file -> --check exits 1 for both CLIs
    assert webhooks_main(["sync", "--dir", str(wh_dir), "--out", str(out_py), "--check"]) == 1
    proc_missing = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dir", str(wh_dir), "--out", str(out_cli), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc_missing.returncode == 1
    assert "missing" in proc_missing.stderr

    # Generate with both and compare byte-for-byte
    assert webhooks_main(["sync", "--dir", str(wh_dir), "--out", str(out_py)]) == 0
    proc_gen = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dir", str(wh_dir), "--out", str(out_cli)],
        capture_output=True,
        text=True,
    )
    assert proc_gen.returncode == 0
    content_py = out_py.read_text(encoding="utf-8")
    content_cli = out_cli.read_text(encoding="utf-8")
    assert content_py == content_cli
    assert content_py.index('"name": "alpha"') < content_py.index('"name": "zeta"')

    # Both --check pass when synced
    assert webhooks_main(["sync", "--dir", str(wh_dir), "--out", str(out_py), "--check"]) == 0
    proc_ok = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dir", str(wh_dir), "--out", str(out_cli), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0

    # Drift -> --check exits 1 with diff hint
    out_py.write_text(content_py + "\n// drifted\n", encoding="utf-8")
    assert webhooks_main(["sync", "--dir", str(wh_dir), "--out", str(out_py), "--check"]) == 1
    proc_drift = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dir", str(wh_dir), "--out", str(out_py), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc_drift.returncode == 1
    assert "out of date" in proc_drift.stderr


def test_reserved_secret_env_rejected_in_both_validators(tmp_path: Path) -> None:
    import re
    from factory.webhooks import _RESERVED_SECRET_ENVS

    bad = _valid_source(name="bad-env")
    bad["auth"]["secret_env"] = "DEPLOY_WORKFLOW_NAME"
    with pytest.raises(ValidationError, match="reserved"):
        WebhookSource.model_validate(bad)
    (tmp_path / "bad-env.yaml").write_text(yaml.safe_dump(bad), encoding="utf-8")
    sync_mod = _load_sync_script()
    with pytest.raises(sync_mod.WebhookValidationError, match="reserved"):
        sync_mod.load_sources_stdlib(tmp_path)

    # Guardrail: every key in control-plane/src/types.ts `Env` must appear in all three denylists
    types_src = (ROOT / "control-plane" / "src" / "types.ts").read_text(encoding="utf-8")
    env_block = re.search(r"export interface Env \{(.*?)\n\}", types_src, re.S)
    assert env_block is not None
    env_keys = set(re.findall(r"^\s+([A-Z][A-Z0-9_]*)\??:", env_block.group(1), re.M))
    assert env_keys == _RESERVED_SECRET_ENVS
    assert env_keys == sync_mod.RESERVED_SECRET_ENVS
    util_src = (ROOT / "control-plane" / "src" / "util.ts").read_text(encoding="utf-8")
    util_block = re.search(r"const RESERVED_ENV_KEYS = new Set\(\[(.*?)\]\);", util_src, re.S)
    assert util_block is not None
    util_keys = set(re.findall(r'"([A-Z][A-Z0-9_]*)"', util_block.group(1)))
    assert env_keys == util_keys


def test_gather_inputs_webhook_fail_closed_for_webhook_run_id(tmp_path: Path) -> None:
    script = ROOT / "scripts" / "gather-inputs.sh"
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    # Webhook run id with unset credentials must fail closed (even when TRIGGER is workflow_dispatch)
    env = {
        "PATH": os.environ["PATH"],
        "INPUTS_DIR": str(inputs_dir),
        "OUT_DIR": str(tmp_path / "out"),
        "WORK_DIR": str(tmp_path / "work"),
        "AGENT": "incident-responder",
        "TRIGGER": "workflow_dispatch",
        "RUN_ID": "incident-responder-202612291834-webhook-honeycomb-trigger-abc123",
    }
    proc = subprocess.run(["bash", str(script), "webhook"], env=env, capture_output=True, text=True)
    assert proc.returncode != 0
    assert "required for webhook-triggered run" in proc.stderr

    # Non-webhook run id with unset credentials skips cleanly
    env_cron = dict(env, RUN_ID="incident-responder-202612290600-daily")
    proc_cron = subprocess.run(["bash", str(script), "webhook"], env=env_cron, capture_output=True, text=True)
    assert proc_cron.returncode == 0
    assert not (inputs_dir / "webhook.json").exists()
