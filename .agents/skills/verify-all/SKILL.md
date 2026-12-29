---
name: verify-all
description: Runs the full local verification matrix matching .github/workflows/ci.yml (Python harness tests, scorers validation, Honeycomb board dry-run, synthetic benchmark validation/replay, target profile and context checks, control-plane tests and dry-run deploy, shellcheck, actionlint, config sync, prompt lint) plus .agents/ customization and ignored-fixture validation.
---

# Verify all

Run the complete local verification suite matching `.github/workflows/ci.yml` plus Antigravity `.agents/` customization checks. Execute from the repository root (`/Users/admin/repos/software-factory`).

## 1. Python harness

Matches all steps of the `python` job in `.github/workflows/ci.yml`:

```sh
uv run pytest -q \
  && uv run python -m factory.scorers validate \
  && uv run python -m factory.skills validate \
  && uv run python -m factory.webhooks validate \
  && scripts/honeycomb-board.sh --dry-run \
  && uv run python -m factory.benchmarks validate --suite benchmarks/synthetic \
  && uv run python -m factory.benchmarks run --suite benchmarks/synthetic --fake-model --out /tmp/bench-out && rm -rf /tmp/bench-out
```

- When running offline or sandboxed without `uv sync`, replace `uv run pytest` with `.venv/bin/pytest` and `uv run python` with `.venv/bin/python`.

## 2. Control plane

```sh
cd control-plane && npm test && npx tsc --noEmit && XDG_CONFIG_HOME=/tmp npx wrangler deploy --dry-run
```

- Note: `.github/workflows/ci.yml` runs `npm test` and `npx tsc --noEmit`; adding `XDG_CONFIG_HOME=/tmp npx wrangler deploy --dry-run` verifies Worker bundling locally without deploying (and keeps Wrangler config/logs in `/tmp` so it runs cleanly inside the sandbox).

## 3. Lint & config sync

```sh
actionlint && shellcheck -x scripts/*.sh .agents/skills/factory-audit/scripts/collect.sh .agents/hooks/*.sh && scripts/check-config-sync.sh
```

- Checks workflow syntax (`actionlint`), shell scripts in `scripts/`, `.agents/skills/factory-audit/scripts/collect.sh`, and `.agents/hooks/*.sh`, and config mirroring across `factory.config.json`, `control-plane/wrangler.jsonc`, `control-plane/src/config.ts`, and `.github/workflows/agent-run.yml`.

## 4. Target profiles & context size

Matches the `profiles` job in `.github/workflows/ci.yml`:

```sh
for d in templates/target examples/fantasy-football; do
  yq -o=json '.' "$d/factory.yml" > /tmp/profile.json
  uv run --frozen python -m factory.schemas validate-profile --file /tmp/profile.json
  uv run --frozen python -m factory.schemas check-context --profile /tmp/profile.json --root "$d"
done
```

- Offline/sandboxed fallback: replace `uv run --frozen python` with `.venv/bin/python`.

## 5. Prompt lint

Matches the `prompt lint` step in `.github/workflows/ci.yml`:

```sh
fail=0
while IFS= read -r f; do
  if [ ! -s "$f" ]; then echo "ERROR $f: prompt is empty"; fail=1; continue; fi
  if ! grep -qi proposal "$f"; then echo "ERROR $f: prompt does not mention 'proposal'"; fail=1; fi
done < <(find agents -type f -name '*.md' ! -path 'agents/*/skills/*' | sort)
while IFS= read -r f; do
  n="$(grep -o '{{target_profile}}' "$f" | wc -l)"
  if [ "$n" -ne 1 ]; then echo "ERROR $f: prompt must contain {{target_profile}} exactly once (found $n)"; fail=1; fi
done < <(find agents -mindepth 2 -type f -name '*.md' ! -name README.md ! -path 'agents/_shared/*' ! -path 'agents/*/skills/*' | sort)
exit "$fail"
```

## 6. Antigravity customization checks

Verify `GEMINI.md`, `.agents/hooks.json`, `.agents/plugins/*/*.json`, and `.agents/skills/*/SKILL.md`:

```sh
bytes="$(wc -c < GEMINI.md)"
[ "$bytes" -lt 24000 ] || { echo "ERROR: GEMINI.md is $bytes bytes (>= 24000)"; exit 1; }
[ "$(head -n1 GEMINI.md)" != "---" ] || { echo "ERROR: GEMINI.md must not have YAML frontmatter"; exit 1; }
jq empty .agents/hooks.json .agents/plugins/*/*.json
for f in .agents/skills/*/SKILL.md; do
  dir="$(basename "$(dirname "$f")")"
  python3 -c '
import sys, pathlib
text = pathlib.Path(sys.argv[1]).read_text()
lines = text.splitlines()
assert lines and lines[0] == "---", f"{sys.argv[1]}: missing opening ---"
end = lines.index("---", 1)
fm = "\n".join(lines[1:end])
assert f"name: {sys.argv[2]}" in fm, f"{sys.argv[1]}: name does not match {sys.argv[2]}"
assert "description:" in fm, f"{sys.argv[1]}: missing description"
' "$f" "$dir"
done
```

## 7. Clean-checkout / ignored-fixture check

Catch newly created fixtures or inputs silently shadowed by `.gitignore` (which still pass locally but disappear in CI checkouts):

```sh
git status --ignored --short
```

- Confirm nothing newly added under `benchmarks/`, `scorers/`, `tests/`, `examples/`, or `templates/` appears as `!!` (only expected runtime/cache entries like `.venv/`, `node_modules/`, `__pycache__/`, `.pytest_cache/`, `.wrangler/`, `/inputs/`, `/out/`, `/work/`).
