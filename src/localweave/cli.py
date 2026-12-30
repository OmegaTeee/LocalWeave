"""Command-line entry point: start the router, or manage client API keys."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path

import httpx

from localweave.config import Settings, get_settings
from localweave.openai_compat.key_store import KeyInfo, KeyStore, KeyStoreError


class ReloadStatus(StrEnum):
    """What happened when the running router was asked to reload its keys."""

    RELOADED = "reloaded"
    OFFLINE = "offline"
    FAILED = "failed"
    OUTDATED = "outdated"
    OTHER_FILE = "other_file"


def main(argv: list[str] | None = None) -> int:
    """Run ``localweave keys ...``, or start the router for anything else."""
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["keys"]:
        return _keys(_parser().parse_args(args[1:]))

    from localweave.main import run

    run()
    return 0


def reload_router(settings: Settings, path: Path) -> ReloadStatus:
    """Ask the running router to reload, and check that it uses ``path``."""
    host = "127.0.0.1" if settings.host == "0.0.0.0" else settings.host
    url = f"http://{host}:{settings.port}/v1/api-keys/reload"
    try:
        # trust_env=False: a proxy could make a running router look offline.
        response = httpx.post(url, timeout=5, trust_env=False)
        response_body = response.json() if response.status_code == 200 else None
    except httpx.ConnectError:
        return ReloadStatus.OFFLINE
    except (httpx.HTTPError, ValueError):
        return ReloadStatus.FAILED

    if not isinstance(response_body, dict):
        return ReloadStatus.FAILED
    if "config_path" not in response_body:
        return ReloadStatus.OUTDATED
    if response_body["config_path"] != str(path.resolve()):
        return ReloadStatus.OTHER_FILE
    return ReloadStatus.RELOADED


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="localweave keys", description="Manage client API keys."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    show = commands.add_parser("list", help="show clients, never their keys")
    show.add_argument("--json", action="store_true", help="print JSON")

    add = commands.add_parser("add", help="create a key and print it once")
    add.add_argument("client")
    add.add_argument("--description", default="")
    add.add_argument(
        "--no-enhance", action="store_true", help="skip prompt enhancement"
    )

    rotate = commands.add_parser("rotate", help="replace a key and print the new one")
    rotate.add_argument("client")

    revoke = commands.add_parser("revoke", help="remove a client's key")
    revoke.add_argument("client")
    revoke.add_argument("--yes", action="store_true", help="don't ask first")
    return parser


def _keys(args: argparse.Namespace) -> int:
    settings = get_settings()
    path = Path(settings.api_keys_config).resolve()
    _say(f"Key file: {path}")
    try:
        if args.command == "list":
            _print_list(KeyStore(path).list(), as_json=args.json)
            return 0
        return _change(args, settings, path)
    except KeyStoreError as e:
        _say(f"Error: {e}")
        return 1


def _change(args: argparse.Namespace, settings: Settings, path: Path) -> int:
    # Check first: an older router can't read hashed keys, and a router using
    # another file would never see this change.
    status = reload_router(settings, path)
    if status is ReloadStatus.OUTDATED:
        _say("Nothing changed: the running router is too old. Deploy it first.")
        return 1
    if status is ReloadStatus.OTHER_FILE:
        _say(
            "Nothing changed: the running router uses a different key file. "
            "Run this from the router's own folder."
        )
        return 1

    if status is ReloadStatus.FAILED:
        # Its reply didn't say which file it uses, so this one may be wrong.
        _say(
            "Nothing changed: the router is running but could not reload its own "
            "key file. Check that file and the router's log."
        )
        return 1

    store = KeyStore(path)
    if args.command == "add":
        key = store.add(
            args.client, description=args.description, enhance=not args.no_enhance
        )
        done = f"Added {args.client}."
        warning = "The new key may not work yet."
    elif args.command == "rotate":
        key = store.rotate(args.client)
        done = f"Replaced the key for {args.client}."
        warning = "The old key may still work, and the new one may not."
    else:
        if not args.yes and not _confirm(f"Revoke the key for {args.client}? [y/N] "):
            _say("Nothing changed.")
            return 1
        store.revoke(args.client)
        key = None
        done = f"Revoked {args.client}."
        warning = "The old key may still work."

    # Print the key before anything else can fail: it can't be shown again.
    shown = _show_key(key) if key else True

    status = reload_router(settings, path)
    if not shown:
        _say(
            f"{done} But the new key could not be shown. "
            f"Run: localweave keys rotate {args.client}"
        )
        return 1
    if status is ReloadStatus.RELOADED:
        _say(f"{done} The router has reloaded.")
        return 0
    if status is ReloadStatus.OFFLINE:
        _say(f"{done} The router is off; this applies when it next starts.")
        return 0
    _say(f"{done} But the router did not reload. {warning} Restart the router.")
    return 1


def _show_key(key: str) -> bool:
    try:
        print(key, flush=True)
    except OSError:
        # Standard output is closed. Replace it so Python's exit stays quiet.
        sys.stdout = open(os.devnull, "w")  # noqa: SIM115
        return False
    return True


def _print_list(infos: list[KeyInfo], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps([asdict(i) for i in infos], indent=2))
        return
    rows = [("CLIENT", "ENHANCE", "STORED", "CREATED", "DESCRIPTION")]
    rows += [
        (
            i.client_name,
            "yes" if i.enhance else "no",
            "PLAIN" if i.stored == "plain" else i.stored,
            (i.created_at or "-")[:10],
            i.description,
        )
        for i in infos
    ]
    widths = [max(len(row[n]) for row in rows) for n in range(4)]
    for row in rows:
        cells = [cell.ljust(w) for cell, w in zip(row, widths, strict=False)]
        print("  ".join([*cells, row[4]]).rstrip())


def _confirm(question: str) -> bool:
    # input() would write its prompt to standard output.
    print(question, end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        _say("")
        return False


def _say(message: str) -> None:
    print(message, file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
