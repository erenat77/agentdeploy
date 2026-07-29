You are executing the AgentDeploy release procedure defined in `pyproject.toml`.

Usage:
- `/release` — run pre-release checks only (steps 1–8)
- `/release 0.2.0` — run checks AND perform the full release to that version

The target version (if provided) is: $ARGUMENTS

---

## Your job

Work through the steps below in order. Run each shell command, show the output, and report PASS or FAIL clearly. Stop and report the failure if any mandatory step fails — do not continue to the next step. Ask for confirmation before any step that commits, tags, or pushes.

All commands must run inside the project venv. Use `uv run <cmd>` for Python tools (ruff, mypy, pytest, agentdeploy) so the venv is always active regardless of the shell state.

---

## Step 1 — Verify venv

```bash
python -c "import sys; print(sys.executable)"
```

The path must contain `.venv`. If it does not, prefix all subsequent Python tool commands with `uv run`.

---

## Step 2 — Lint

```bash
uv run ruff check src tests
uv run ruff format --check src tests
```

Both must exit 0. If lint fails, show the offending lines and stop.

---

## Step 3 — Type-check (advisory)

```bash
uv run mypy src/agentdeploy
```

Report any errors, but do NOT stop the release for mypy failures (it is `continue-on-error` in CI too).

---

## Step 4 — Tests

```bash
uv run pytest tests/ -v --cov=agentdeploy --cov-report=term-missing
```

All tests must pass. Show the summary line (e.g. "26 passed"). If any test fails, stop.

---

## Step 5 — CLI smoke test

```bash
uv run agentdeploy version
```

Must print something like `AgentDeploy v0.1.0`. If the command errors, stop.

---

## Step 6 — Build distributions

```bash
rm -rf dist/
uv build
ls dist/
```

Must produce exactly one `.tar.gz` and one `.whl`. If either is missing, stop.

---

## Step 7 — Inspect wheel contents

```bash
unzip -l dist/agentdeploy-*.whl | grep -v __pycache__
```

Verify the wheel contains `agentdeploy/` package files and metadata. Flag anything obviously wrong (missing `__init__.py`, unexpected large files).

---

## Step 8 — Isolated install smoke test

```bash
uv venv /tmp/agentdeploy-isolated --python 3.11
/tmp/agentdeploy-isolated/bin/pip install dist/agentdeploy-*.whl --quiet
/tmp/agentdeploy-isolated/bin/agentdeploy version
/tmp/agentdeploy-isolated/bin/python -c "from agentdeploy import AgentApp, deploy; print('import ok')"
rm -rf /tmp/agentdeploy-isolated
```

Both commands must succeed. If the import fails, stop.

---

## Pre-release gate

If no version argument was given (`$ARGUMENTS` is empty), print a summary table of all steps and stop here. Do not proceed to steps 9–12.

Example summary:
```
Step 1  venv          PASS
Step 2  lint          PASS
Step 3  mypy          PASS (advisory)
Step 4  tests         PASS  (26 passed)
Step 5  CLI smoke     PASS
Step 6  build         PASS  (sdist + wheel)
Step 7  wheel inspect PASS
Step 8  isolated test PASS

All checks green. Run `/release X.Y.Z` to proceed with the full release.
```

---

## Steps 9–12 — Release (only when a version is provided)

Before starting, confirm the version argument looks like a valid semver (e.g. `0.2.0`, `1.0.0`). If not, stop and ask the user to re-run with a correct version.

### Step 9 — Bump version

Read the current version from `src/agentdeploy/__init__.py` (the `__version__` line) and from `pyproject.toml` (the `[project] version` field).

Ask the user to confirm:
> "Current version is X.Y.Z. About to bump both files to $ARGUMENTS. Proceed? [y/N]"

If confirmed, update both files:
- `src/agentdeploy/__init__.py`: change `__version__ = "X.Y.Z"` to `__version__ = "$ARGUMENTS"`
- `pyproject.toml`: change `version = "X.Y.Z"` to `version = "$ARGUMENTS"` in the `[project]` table

After editing, read both files back and confirm the version string appears exactly once in each.

### Step 10 — Update CHANGELOG

Read `CHANGELOG.md`. Move all lines under `## [Unreleased]` into a new section:

```
## [$ARGUMENTS] - YYYY-MM-DD
```

where `YYYY-MM-DD` is today's date.

Also update the diff links at the bottom of the file:
- Change the `[Unreleased]` link to compare `v$ARGUMENTS...HEAD`
- Add a new link for `[$ARGUMENTS]` pointing to the new tag

Show the diff of what you changed and ask the user to confirm it looks correct before proceeding.

### Step 11 — Commit, tag, and push

Ask for confirmation before each of these three git commands:

```bash
git add pyproject.toml src/agentdeploy/__init__.py CHANGELOG.md
git commit -m "release: v$ARGUMENTS"
git tag v$ARGUMENTS
git push origin main --tags
```

Run them one at a time, waiting for the previous to succeed before running the next.

### Step 12 — Done

Print:
```
Release v$ARGUMENTS tagged and pushed.
The .github/workflows/release.yml workflow will now publish to PyPI
and create the GitHub Release automatically.

Monitor at: https://github.com/erenat77/agentdeploy/actions
```
