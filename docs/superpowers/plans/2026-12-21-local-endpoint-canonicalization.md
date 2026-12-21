# Local Endpoint Canonicalization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make OpenCode local provider naming and cleanup deterministic from configured host/port without relying on model API availability.

**Architecture:** Add pure endpoint identity and provider-cleanup helpers, then expose an offline CLI path with dry-run and a backup before deletions. Normal write syncs use the same cleanup while preserving canonical model lists when discovery fails; documentation and installed mirrors are kept in sync with the repository source.

**Tech Stack:** Python 3.10+, standard library, `unittest`, JSON/JSONC config.

**Spec:** `docs/superpowers/specs/2026-12-21-local-endpoint-canonicalization-design.md`

## Global Constraints

- Recognized ports are LM Studio `1234`, Ollama `11434`, and llama.cpp `18080`.
- Canonical provider key/display name are `<host>-<service>` and `<host> <Service>`.
- Offline cleanup makes no API calls and does not alter models of a canonical provider.
- An unavailable or invalid API response preserves existing canonical models; a valid response, including an empty list, is authoritative.
- Unknown ports and unrelated OpenCode settings remain untouched; offline cleanup does not modify pi-agent.
- `--list` is read-only.

## Review Focus

- Duplicate aliases for one endpoint: only the exact canonical key and display name remain (Task 1).
- Canonical models during an API outage: existing IDs and metadata remain unchanged (Task 3).
- Valid empty model snapshot: canonical model map is cleared (Task 3).
- Unknown ports and unrelated providers: entries remain unchanged (Task 1).
- Offline/dry-run safety: no HTTP calls, writes, or backup on dry-run (Task 2).

---

### Task 1: Endpoint identity and strict provider cleanup

**Files:**
- Modify: `scripts/sync_ollama_models.py`
- Test: `tests/test_sync_models.py`

**Interfaces:**
- Produce `canonical_provider_identity(base_url: str) -> tuple[str, str] | None`, returning the expected provider key and display name for supported ports.
- Produce `canonicalize_opencode_providers(providers: dict) -> list[str]`, removing recognized local provider entries whose key or display name is not canonical and returning removed keys.

- [ ] **Step 1: Add failing unit tests** for each supported port, unsupported ports, URL `/v1` and trailing-slash normalization, duplicate aliases, wrong key/name, and unrelated provider preservation.
- [ ] **Step 2: Run focused tests** with `python -m unittest discover -s tests -p 'test_sync_models.py' -v`; confirm the new cases fail.
- [ ] **Step 3: Implement the pure helpers** using the endpoint URL host and explicit port; do not infer names from model IDs.
- [ ] **Step 4: Run focused tests** with `python -m unittest discover -s tests -p 'test_sync_models.py' -v`; confirm canonical entries survive, noncanonical recognized entries are removed, and unknown ports are untouched.

### Task 2: Offline canonicalization CLI and backup

**Files:**
- Modify: `scripts/sync_ollama_models.py`
- Test: `tests/test_sync_models.py`

**Interfaces:**
- Add `--canonicalize` for config-only cleanup and `--dry-run` for a read-only report with that mode.
- Implement `canonicalize_config_file(config_path: Path, dry_run: bool = False) -> list[str]` to parse the config, report removals, create a timestamped backup before destructive writes, and preserve the config’s JSON/JSONC format.

- [ ] **Step 1: Add failing tests** for offline CLI invocation with a temporary config, no API calls, backup creation before deletion, and dry-run leaving bytes and backup state unchanged.
- [ ] **Step 2: Run focused tests** with `python -m unittest discover -s tests -p 'test_sync_models.py' -v`; confirm they fail for the missing CLI/helper behavior.
- [ ] **Step 3: Implement the offline mode**; reject `--dry-run` unless paired with `--canonicalize`.
- [ ] **Step 4: Run focused tests** with `python -m unittest discover -s tests -p 'test_sync_models.py' -v`; confirm no network call occurs and dry-run is read-only.

### Task 3: Apply cleanup during sync and preserve models on outages

**Files:**
- Modify: `scripts/sync_ollama_models.py`
- Test: `tests/test_sync_models.py`

**Interfaces:**
- Normal write syncs call the Task 1 cleanup on the OpenCode provider map, even when all requested endpoint discoveries fail.
- `--list` performs neither sync nor cleanup.

- [ ] **Step 1: Add failing tests** for cleanup after successful discovery, cleanup with all endpoints unavailable while preserving canonical model IDs, and an authoritative valid empty response.
- [ ] **Step 2: Run the focused tests** and confirm the expected failures.
- [ ] **Step 3: Integrate cleanup into normal write syncs** without clearing canonical models on failed/invalid discovery; leave pi-agent behavior unchanged.
- [ ] **Step 4: Run the complete suite** with `python -m unittest discover -s tests -v` and confirm all tests pass.

### Task 4: Publish consistent instructions and update installed copies

**Files:**
- Modify: `SKILL.md`
- Modify: `README.md`
- Modify: `.claude/skills/locall-llm-installer/SKILL.md`
- Modify: `opencode/skills/locall-llm-installer/SKILL.md`
- Modify: `agents/skills/locall-llm-installer/SKILL.md`
- Update root, `.claude`, `agents`, and `opencode` installed copies under `~/.agents/skills/locall-llm-installer/`

- [ ] **Step 1: Update the skill instructions and README** with the port map, canonical naming, strict cleanup, offline/dry-run use, outage preservation, and valid-empty behavior.
- [ ] **Step 2: Verify the `.claude`, OpenCode, and agents skill mirrors** match the root `SKILL.md`.
- [ ] **Step 3: Copy the tested source files to the installed skill directory** without modifying OpenCode or pi-agent model configs.
- [ ] **Step 4: Verify installed/source script and skill hashes**, inspect `git diff --check`, and run the full test suite again.
- [ ] **Step 5: Commit and push the skill update** to `armel-felipe/locall-llm-installer` on `main`, then verify the remote commit and clean worktree.
