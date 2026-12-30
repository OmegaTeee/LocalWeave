# `localweave keys` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `localweave keys` command that creates, lists, replaces and revokes client API keys, storing only their hashes.

**Architecture:** A new `KeyStore` owns every write to `api-keys.json`. `ApiKeyManager` keeps reading that file, and learns to look keys up by hash. A new `cli.py` connects the two and asks the running router to reload.

**Tech Stack:** Python 3.11+, argparse, pydantic, httpx, FastAPI, pytest. No new dependencies.

**Spec:** [`docs/superpowers/specs/2026-12-30-localweave-keys-design.md`](../specs/2026-12-30-localweave-keys-design.md)

## Global Constraints

- Keys are `lw_` plus `secrets.token_urlsafe(32)`. Stored names are `sha256:<hex>`.
- Never print, log or put in an error message a key or its hash. The one exception is the new key that `add` and `rotate` print once.
- Only a new key, or the output of `list`, goes to standard output. Everything else goes to standard error.
- `localweave` with no arguments must still start the router, because launchd runs it that way.
- Existing plain-text keys keep working until they are replaced.
- Tests use `tmp_path` and made-up keys. Never read or change a real `api-keys.json`.
- The repo is public: no real client lists, home paths, names or emails.

**Branch:** `feat/localweave-keys`, created from the branch that holds this plan.

**Running tests:** set up `.venv` as in the README, then run `python -m pytest -q` from the repo root. The unit tests take about two seconds.

## Review Focus

- **The same client listed twice in an old file:** `rotate` leaves one key, and `revoke` removes both. (Task 1)
- **A hand-edited file with extra fields:** saving keeps fields this code doesn't know. (Task 1)
- **The running router is an older version:** the command stops before changing the file. (Task 3)
- **The command runs in a folder whose file isn't the router's:** it stops before changing the file. (Task 3)
- **The reload fails after a new key is saved:** the key is still printed, so it isn't lost. (Task 3)

---

### Task 1: Key store

**Files:**
- Create: `src/localweave/openai_compat/key_store.py`
- Modify: `src/localweave/openai_compat/models.py` (`ApiKeyConfig`), `.gitignore`
- Test: `tests/unit/test_key_store.py`

**Interfaces:**
- Produces:
  - `HASH_PREFIX = "sha256:"`, `generate_key() -> str`, `hash_key(token: str) -> str`
  - `class KeyStoreError(Exception)`
  - `KeyInfo`, a frozen dataclass: `client_name: str`, `enhance: bool`, `description: str`, `created_at: str | None`, `stored: Literal["hashed", "plain"]`
  - `KeyStore(path: Path)` with `list() -> list[KeyInfo]`, `add(client_name: str, *, description: str = "", enhance: bool = True) -> str`, `rotate(client_name: str) -> str`, `revoke(client_name: str) -> None`
  - `ApiKeyConfig.created_at: str | None = None`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.fixture
def path(tmp_path):
    p = tmp_path / "api-keys.json"
    p.write_text(json.dumps({"keys": {
        "old-secret": {"client_name": "old-app", "enhance": False, "description": "Old", "note": "keep me"},
        "other-secret": {"client_name": "other"},
    }}))
    return p

def entries(path):
    return json.loads(path.read_text())["keys"]

def test_add_stores_only_the_hash(path):
    key = KeyStore(path).add("my-app", description="My app")
    assert key.startswith("lw_") and len(key) == 46
    assert key not in path.read_text()
    entry = entries(path)[hash_key(key)]
    assert entry["client_name"] == "my-app" and entry["enhance"] is True
    assert datetime.fromisoformat(entry["created_at"]).tzinfo is not None

def test_rotate_keeps_settings_and_drops_old_key(path):
    key = KeyStore(path).rotate("old-app")
    assert "old-secret" not in path.read_text()
    entry = entries(path)[hash_key(key)]
    assert (entry["enhance"], entry["description"], entry["note"]) == (False, "Old", "keep me")

def test_revoke_removes_only_that_client(path):
    KeyStore(path).revoke("old-app")
    assert list(entries(path)) == ["other-secret"]

def test_client_listed_twice(path):
    data = {"keys": {"a": {"client_name": "twin"}, "b": {"client_name": "twin"}}}
    path.write_text(json.dumps(data))
    KeyStore(path).rotate("twin")
    assert len(entries(path)) == 1
    path.write_text(json.dumps(data))
    KeyStore(path).revoke("twin")
    assert entries(path) == {}

@pytest.mark.parametrize("change", [
    lambda s: s.add("old-app"), lambda s: s.add("Bad Name"), lambda s: s.add(""),
    lambda s: s.rotate("missing"), lambda s: s.revoke("missing"),
])
def test_refused_changes_leave_file_alone(path, change):
    before = path.read_bytes()
    with pytest.raises(KeyStoreError):
        change(KeyStore(path))
    assert path.read_bytes() == before

@pytest.mark.parametrize("text", ["{broken", "[]", '{"keys": []}', '{"keys": {"s3cret": {}}}'])
def test_invalid_file_is_left_alone(path, text):
    path.write_text(text)
    with pytest.raises(KeyStoreError) as err:
        KeyStore(path).add("my-app")
    assert path.read_text() == text and "s3cret" not in str(err.value)

def test_missing_file_is_not_created(tmp_path):
    with pytest.raises(KeyStoreError):
        KeyStore(tmp_path / "api-keys.json").add("my-app")
    assert not (tmp_path / "api-keys.json").exists()

def test_saved_file_is_private(path):
    path.chmod(0o644)
    KeyStore(path).add("my-app")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

def test_simultaneous_adds_lose_nothing(path):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: KeyStore(path).add(f"app-{i}"), range(20)))
    assert len(entries(path)) == 22

def test_list_reports_storage_without_keys(path):
    KeyStore(path).add("my-app")
    infos = {i.client_name: i for i in KeyStore(path).list()}
    assert infos["old-app"].stored == "plain" and infos["my-app"].stored == "hashed"
    assert "old-secret" not in repr(infos) and "sha256:" not in repr(infos)
```

- [ ] **Step 2: Run them.** `python -m pytest tests/unit/test_key_store.py -q`. Expected: an import error for `key_store`.

- [ ] **Step 3: Implement `key_store.py` and add `created_at`**
  - `add` accepts names matching `^[a-z0-9][a-z0-9._-]{0,63}$`. `rotate` and `revoke` accept any name already in the file.
  - Work on the raw JSON so unknown fields survive. Check each entry with `ApiKeyConfig`, and don't include pydantic's message in the error, because it can quote the key.
  - `rotate` copies the first matching entry's settings, then sets a new `created_at` (UTC, ISO 8601).
  - For every change: resolve symlinks, take `fcntl.flock` on `<path>.lock`, read, change, write a mode `0600` temporary file in the same folder, `fsync`, then `os.replace`. Delete the temporary file if anything fails.
  - Add `configs/api-keys.json.lock` to `.gitignore`.

- [ ] **Step 4: Run the tests again.** Expected: all pass.
- [ ] **Step 5: Commit.** `feat(keys): add hashed client key store`

---

### Task 2: Router accepts hashed keys and reports failed reloads

**Files:**
- Modify: `src/localweave/openai_compat/auth.py`, `src/localweave/openai_compat/router.py` (`reload_api_keys`)
- Test: `tests/unit/test_api_key_auth.py`

**Interfaces:**
- Consumes: `HASH_PREFIX`, `hash_key`, `KeyStore` from Task 1.
- Produces:
  - `class ApiKeysLoadError(Exception)` in `auth.py`
  - `ApiKeyManager.reload() -> None` raises it when the file is missing or invalid, and keeps the previous keys. `load()`, used at startup, still only logs.
  - `POST /v1/api-keys/reload` returns 200 with `message`, `count` and the new `config_path` (absolute, symlinks resolved), or 500 with `detail.error.message`.

- [ ] **Step 1: Write the failing tests**

Build the app with `Settings(config_dir=…, data_dir=…)` and `create_app`, as `tests/unit/test_server_actions.py` does. The `path` fixture is that app's `api-keys.json`, holding `{"keys": {"old-secret": {"client_name": "old-app"}}}`, and `manager` is an `ApiKeyManager(path)` after `load()`.

```python
def test_plain_key_works_until_rotated(path, manager):
    assert manager.validate_token("old-secret").client_name == "old-app"
    key = KeyStore(path).rotate("old-app")
    manager.reload()
    assert manager.validate_token("old-secret") is None
    assert manager.validate_token(key).client_name == "old-app"

def test_stored_hash_is_not_a_key(path, manager):
    key = KeyStore(path).add("my-app")
    manager.reload()
    assert manager.validate_token(hash_key(key)) is None

@pytest.mark.parametrize("break_file", [lambda p: p.write_text("{broken"), lambda p: p.unlink()])
def test_failed_reload_keeps_previous_keys(path, manager, break_file):
    break_file(path)
    with pytest.raises(ApiKeysLoadError):
        manager.reload()
    assert manager.validate_token("old-secret") is not None

def test_startup_survives_a_broken_file(path):
    path.write_text("{broken")
    fresh = ApiKeyManager(path)
    fresh.load()
    assert fresh.key_count == 0

def test_reload_endpoint(client, path):
    ok = client.post("/v1/api-keys/reload")
    assert ok.status_code == 200
    assert ok.json()["count"] == 1 and ok.json()["config_path"] == str(path.resolve())
    path.write_text('{"keys": {"s3cret": {}}}')
    for url in ("/v1/api-keys/reload", "/dashboard/actions/reload-api-keys"):
        failed = client.post(url)
        assert failed.status_code == 500 and "s3cret" not in failed.text
```

- [ ] **Step 2: Run them.** `python -m pytest tests/unit/test_api_key_auth.py -q`. Expected: failures.

- [ ] **Step 3: Implement**
  - `validate_token`: reject anything starting with `HASH_PREFIX`, then look up `hash_key(token)`, then the plain token.
  - The endpoint calls `audit_event` with `status="failed"` when a reload fails.
  - The dashboard action already turns exceptions into a 500, so `dashboard/router.py` shouldn't need a change.
  - Neither the logs nor `ApiKeysLoadError` may include pydantic's message.

- [ ] **Step 4: Run the full suite.** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit.** `feat(keys): validate hashed keys and report failed reloads`

---

### Task 3: The command

**Files:**
- Create: `src/localweave/cli.py`
- Modify: `pyproject.toml` (`localweave = "localweave.cli:main"`), `README.md`, `docs/components.md`, `configs/api-keys.example.json`
- Test: `tests/unit/test_cli_keys.py`

**Interfaces:**
- Consumes: `KeyStore`, `KeyStoreError` (Task 1); the reload response (Task 2); `get_settings()`; `localweave.main.run`.
- Produces:
  - `main(argv: list[str] | None = None) -> int`
  - `reload_router(settings: Settings, path: Path) -> ReloadStatus`
  - `ReloadStatus`, a string enum: `RELOADED`, `OFFLINE`, `FAILED`, `OUTDATED`, `OTHER_FILE`

- [ ] **Step 1: Write the failing tests**

The `path` fixture is a temporary `api-keys.json` with `old-secret` for `old-app`. Patch `localweave.cli.get_settings` to use it. The `router` fixture patches `localweave.cli.reload_router` and defaults to `RELOADED`.

```python
def test_no_arguments_starts_router():
    with patch("localweave.main.run") as run:
        assert main([]) == 0
    run.assert_called_once_with()

@pytest.mark.parametrize("argv", [["add", "my-app"], ["rotate", "old-app"]])
def test_only_the_key_goes_to_stdout(path, router, capsys, argv):
    assert main(["keys", *argv]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("lw_") and out.count("\n") == 1
    assert out.strip() not in err and str(path) in err

@pytest.mark.parametrize("status", [ReloadStatus.OUTDATED, ReloadStatus.OTHER_FILE])
def test_stops_before_saving_when_router_does_not_match(path, router, capsys, status):
    router.return_value = status
    before = path.read_bytes()
    assert main(["keys", "add", "my-app"]) == 1
    assert path.read_bytes() == before and capsys.readouterr().out == ""

def test_offline_router_is_fine(path, router, capsys):
    router.return_value = ReloadStatus.OFFLINE
    assert main(["keys", "add", "my-app"]) == 0
    assert "next starts" in capsys.readouterr().err

def test_failed_reload_still_shows_new_key(path, router, capsys):
    router.side_effect = [ReloadStatus.RELOADED, ReloadStatus.FAILED]
    assert main(["keys", "rotate", "old-app"]) == 1
    out, err = capsys.readouterr()
    assert out.startswith("lw_") and "old key may still work" in err

@pytest.mark.parametrize("answer, code, kept", [("y", 0, False), ("", 1, True), (EOFError, 1, True)])
def test_revoke_asks_first(path, router, answer, code, kept):
    with patch("builtins.input", side_effect=[answer]):
        assert main(["keys", "revoke", "old-app"]) == code
    assert ("old-secret" in path.read_text()) is kept

def test_revoke_yes_skips_question(path, router):
    with patch("builtins.input", side_effect=AssertionError):
        assert main(["keys", "revoke", "old-app", "--yes"]) == 0

@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_list_never_shows_keys(path, router, capsys, extra):
    main(["keys", "add", "my-app", "--no-enhance"])
    key = capsys.readouterr().out.strip()
    assert main(["keys", "list", *extra]) == 0
    out = capsys.readouterr().out
    assert "old-app" in out and "my-app" in out
    assert not any(s in out for s in ("old-secret", key, "sha256:"))
    if extra:
        assert set(json.loads(out)[0]) == {"client_name", "enhance", "description", "created_at", "stored"}
```

Test `reload_router` separately with a patched `httpx.post`:

| Response | Status |
| --- | --- |
| 200, matching `config_path` | `RELOADED` |
| 200, different `config_path` | `OTHER_FILE` |
| 200, no `config_path` | `OUTDATED` |
| 500, a timeout, or a body that isn't JSON | `FAILED` |
| `httpx.ConnectError` | `OFFLINE` |

- [ ] **Step 2: Run them.** `python -m pytest tests/unit/test_cli_keys.py -q`. Expected: an import error for `localweave.cli`.

- [ ] **Step 3: Implement `cli.py`**
  - Only a first argument of `keys` is handled here. Anything else calls `localweave.main.run()`, imported at that point.
  - `add`, `rotate` and `revoke` call `reload_router` before saving and stop on anything except `RELOADED` or `OFFLINE`. They call it again after saving. `list` never contacts the router.
  - `FAILED` stops the command too: the router didn't say which file it uses, so this one may be the wrong one.
  - Print a new key before reporting the second reload.
  - Use port `settings.port`, a 5-second timeout, and `127.0.0.1` when the host is `0.0.0.0`.
  - `KeyStoreError` prints its message to standard error and returns 1. Ask the revoke question on standard error.

- [ ] **Step 4: Document it.** Add a "Client API keys" section to the README with the four commands and `| pbcopy`. Say to run `add` and `rotate` yourself rather than through an agent. Change the README setup step and `configs/api-keys.example.json` to start from `{"keys": {}}`.

- [ ] **Step 5: Run everything.** `python -m pytest -q` and `ruff check src tests`. Expected: both pass.
- [ ] **Step 6: Commit.** `feat(keys): add localweave keys command`

---

### Task 4: `localweave-keys` shell function (dotfiles repo)

**Files:**
- Create: `config/zsh/functions/localweave-keys`
- Modify: `docs/user-manuals/functions-overview.md`, `README.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: the deployed `.venv/bin/localweave keys` from Task 3. Do this task after LocalWeave is deployed.

- [ ] **Step 1: Create the function.** Start it with `#autoload` and `emulate -L zsh`. In a subshell, `cd` to `${XDG_DATA_HOME:-$HOME/.local/share}/localweave`, then run `.venv/bin/localweave keys "$@"`.
- [ ] **Step 2: Check it.** `zsh scripts/lint.zsh`, then `zsh -lic 'source scripts/check-commands.zsh; localweave-keys list'`. Expected: lint passes, the function is found, and the path shown is the deployed file.
- [ ] **Step 3: Update the docs and commit.** `feat(zsh): add localweave-keys function`

---

## After merging (run by the owner, not an agent)

1. Run `scripts/deploy.zsh`, then finish Task 4.
2. Run `localweave-keys list`.
3. Revoke clients nobody uses. Rotate the others one at a time with `localweave-keys rotate <client> | pbcopy`, then update and test that app.
4. When no row says `PLAIN`, delete leftover copies of the old file.
5. Don't roll the router back past this change once hashed keys exist.
