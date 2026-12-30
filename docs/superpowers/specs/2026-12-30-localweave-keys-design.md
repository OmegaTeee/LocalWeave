# `localweave keys` design

**Status:** draft, waiting for approval. Nothing is built.
**Size:** small change to one module, plus a new command.

## Why

Apps that call LocalWeave's `/v1` API send a client key. Today those keys are made up by hand and stored as plain text in `configs/api-keys.json`. LocalWeave can load, check and reload them, but it can't add, replace or revoke one.

This command does that safely. The planned project admin and menu bar app can use the same code later.

## Goals

- Add, list, replace and revoke client keys without editing JSON.
- Generate keys that can't be guessed.
- Store only a fingerprint (hash), so reading the file doesn't reveal a key.
- Keep existing keys working until each one is replaced.

## Not goals

- A menu bar app or dashboard page.
- "Last used" tracking, expiry dates or per-key permissions.
- Finding or updating the apps that use a key.
- Protecting the MCP routes. Client keys only guard `/v1/chat/completions` and `/v1/responses`.
- Letting a language model create or read keys.

## What you'd see

```console
$ localweave keys list
CLIENT    ENHANCE  STORED  CREATED     DESCRIPTION
codex     yes      hashed  2026-12-30  Codex CLI
old-app   yes      PLAIN   -           Replace this key

$ localweave keys add my-app --description "My app"
lw_…                                   <- the key, shown only once
Added my-app. The router has reloaded.

$ localweave keys rotate codex         # new key; the old one stops working
$ localweave keys revoke old-app       # asks first; --yes skips the question
```

- `add` also takes `--no-enhance`. It refuses a client name that already exists.
- `rotate` keeps the client's settings.
- `list` never prints a key or its hash. `list --json` gives the same fields to other tools.
- Only the key goes to standard output, so `localweave keys add my-app | pbcopy` copies it without showing it. Messages go to standard error.
- Plain `localweave` still starts the router, because launchd depends on that.

## How it works

**Key format.** `lw_` plus `secrets.token_urlsafe(32)`, which is 256 random bits. SHA-256 is enough to store it: slow password hashes exist to protect short, guessable secrets.

**File format.** The shape stays the same. A stored name becomes `sha256:<hex>` instead of the key itself:

```json
{
  "keys": {
    "sha256:9f2c…": {
      "client_name": "my-app",
      "enhance": true,
      "description": "My app",
      "created_at": "2026-12-30T12:00:00Z"
    }
  }
}
```

**Checking a key.** `validate_token` hashes the key it receives and looks that up. If there's no match, it tries the old plain-text form. It must first reject any received key starting with `sha256:`. Otherwise someone who read the file could send a stored hash as if it were a key.

**Saving.** Lock the file, re-read it, write a temporary file readable only by its owner (mode `0600`), then swap it into place. If the existing file is missing or invalid, stop with an error and change nothing. Don't keep a backup, because it would hold the old plain-text keys.

**Reloading.** After saving, call the existing `POST /v1/api-keys/reload`:

- If the router is off, say the change applies when it next starts.
- If the reload fails, say so clearly and exit with an error. After `revoke` or `rotate`, the old key may still work.

`ApiKeyManager.load()` currently logs a bad file and keeps the old keys, while the endpoint still reports success. Change reload to return an error in that case. It should still keep the old keys, so a typo doesn't lock every app out.

**Finding the right file.** `configs/` is resolved from the current folder, so running the command in a source checkout would edit that checkout's file, not the live one. Every command prints the path it uses. A small `localweave-keys` shell function in the dotfiles repo will run the deployed copy from its own folder.

## Approaches considered

| Approach | Verdict |
| --- | --- |
| **Hashed JSON file plus a command** | **Chosen.** Small change; keeps the current file, reload and settings |
| Keep every client key in the macOS Keychain | The router only needs to recognise a key, not read it back. This would also tie client keys to macOS |
| Move keys to SQLite | Useful for "last used" later, but more than a handful of keys needs |
| Add create and revoke web endpoints | The router has no admin login, so any local program could create itself a key |

## Files

- `src/localweave/openai_compat/auth.py`: hashing, lookup and reload errors.
- `src/localweave/openai_compat/models.py`: optional `created_at`.
- `src/localweave/openai_compat/key_store.py` (new): add, rotate, revoke and safe saving.
- `src/localweave/cli.py` (new): the `keys` commands; anything else starts the router as today.
- `src/localweave/openai_compat/router.py`, `src/localweave/dashboard/router.py`: report a failed reload.
- `pyproject.toml`: point the `localweave` script at `cli.py`.
- `configs/api-keys.example.json`, `README.md`, `docs/components.md`: document the command.

## Tests

- A new key works, and the file doesn't contain it.
- An old plain-text key still works, then stops after `rotate`.
- A stored `sha256:…` value is rejected when sent as a key.
- `revoke` removes only the named client.
- A duplicate name, unknown name or invalid file changes nothing.
- The saved file has mode `0600`, and two saves at once lose nothing.
- A failed reload is reported, and the previous keys keep working.
- `list` and `list --json` never contain a key or hash.
- `localweave` with no arguments still starts the router.

## Rolling it out

1. Merge and deploy the new router code **before** creating any hashed keys. The old code doesn't understand them.
2. Run `keys list` against the live file.
3. Revoke clients nobody uses. Rotate the rest one at a time, updating and testing each app.
4. Check that `keys list` shows no `PLAIN` rows, then delete leftover copies of the old file.

After step 3, don't roll the router back to the old code. Hashed keys would stop working there, and the old code would accept the stored hash itself as a key.
