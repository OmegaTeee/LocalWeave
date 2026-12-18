# LocalWeave Rename Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Execution: native, inline in this session (user directed the work directly). No commits — user did not ask for any, and the tree has unrelated pre-existing modifications.

**Goal:** Rename PromptHub to LocalWeave everywhere, install under the `localweave` namespace, move ports to 9100/9180, and run all diagnostics.

**Architecture:** Mechanical rename via `git mv` for paths + ordered `perl` substitutions over tracked text files, then reinstall editable and run the three existing suites.

**Tech Stack:** Python 3.13 (`.venv`), setuptools editable installs, Node 26 (bridge), pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-localweave-rename-design.md`

## Global Constraints
- Full rename, no shim: `prompthub`→`localweave`, `PromptHub`→`LocalWeave`, `PROMPTHUB`→`LOCALWEAVE`, `prompthub_rag`→`localweave_rag`, `com.prompthub`→`com.localweave`, `~/.prompthub`→`~/.localweave`.
- Ports: core 9090→**9100**, LLM upstream 18080→**9180** (all files incl. `.env.example`, `settings.py` defaults, bridge/RAG/cli-coder/llm-daemon/harness URL defaults, launchd templates, presets).
- Exclusions: `.git/`, `.venv/`, `node_modules/`, `*.pyc`, `.DS_Store`. Untracked `.env`: mechanical key/value update only, never read aloud or committed.
- No logic changes; no new tests. Known-stale RAG integration tests (4) remain reported failures.

## Review Focus
- A missed `prompthub` string in a template/config breaks runtime discovery → final grep must be empty over tracked files.
- Import rename missed in one file → core pytest collection catches it.
- Port default missed in a stdio package → grep for `9090|18080` after rename must be empty over tracked files (external docs citing old ports updated too).
- Editable install serving stale `prompthub` namespace → uninstall old dists first, verify `import localweave` + console script.
- `.env` secrets leaked via shell output → update `.env` with `perl -i` without printing it.

---

### Task 1: Rename paths and text
**Files:** all tracked files (66 files with matches + path renames)
- [ ] `git mv src/prompthub src/localweave`; `git mv bridge/prompthub-bridge.js bridge/localweave-bridge.js`; `git mv packages/rag/prompthub_rag packages/rag/localweave_rag`
- [ ] Delete stale `__pycache__` under renamed dirs
- [ ] Ordered substitutions over tracked text: `PROMPTHUB`→`LOCALWEAVE`, `PromptHub`→`LocalWeave`, `prompthub`→`localweave`, `com.localweave` already covered by lowercase pass; ports `9090`→`9100`, `18080`→`9180` (word-boundary where needed; inspect collateral like `19090`→none expected)
- [ ] Mechanical `.env` port/key update (untracked, no output)
- [ ] Verify: `git grep -i prompthub` empty; `git grep -E '9090|18080'` empty; review `git diff --stat`

### Task 2: Reinstall under new namespace
- [ ] `.venv/bin/python -m pip uninstall -y prompthub prompthub-rag`
- [ ] `.venv/bin/python -m pip install -e ".[dev]" -e packages/rag`
- [ ] Verify: `import localweave`, `localweave --help` (console script exists), `import localweave_rag`

### Task 3: Diagnostics
- [ ] Core: `.venv/bin/python -m pytest -q` → expect 164 passed
- [ ] Bridge: `node --check bridge/localweave-bridge.js && node --test bridge/bridge-result.test.js` → expect 2 passed
- [ ] RAG: `cd packages/rag && ../../.venv/bin/python -m pytest -q` → expect 42 passed, 1 skipped, 4 known-stale failures
- [ ] Smoke: confirm defaults 9100/9180 in `settings.py` and `.env.example`
