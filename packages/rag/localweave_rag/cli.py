"""Administrative CLI for synchronization, model checks, and approved patches."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import RagSettings
from .ornith import RagDependencyError
from .proposals import PatchValidationError, ProposalStore, apply_proposal
from .service import get_service


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ragctl")
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", help="Synchronize the repository index")
    sync.add_argument("--full", action="store_true", help="Rebuild the full index")
    commands.add_parser("status", help="Show local index and model configuration")
    models = commands.add_parser("models", help="Manage required local models")
    models.add_subparsers(dest="models_command", required=True).add_parser(
        "ensure", help="Ensure Ornith is loaded in LM Studio"
    )
    proposal = commands.add_parser("proposal", help="Inspect stored proposals")
    proposal_sub = proposal.add_subparsers(dest="proposal_command", required=True)
    show = proposal_sub.add_parser("show", help="Print one stored proposal")
    show.add_argument("proposal_id")
    apply_command = commands.add_parser(
        "apply", help="Apply one reviewed proposal without committing"
    )
    apply_command.add_argument("proposal_id")
    apply_command.add_argument("--digest", required=True)
    return parser


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, default=str))


async def _run_async(args: argparse.Namespace) -> int:
    service = get_service()
    if args.command == "sync":
        _print(await service.sync(full=args.full))
    elif args.command == "status":
        _print(await service.status())
    elif args.command == "models":
        loaded = await asyncio.to_thread(service.ornith.loader.ensure_loaded)
        _print({"model": service.settings.ornith_model, "loaded_now": loaded})
    return 0


def run(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in {"sync", "status", "models"}:
            return asyncio.run(_run_async(args))
        settings = RagSettings()
        store = ProposalStore(settings.proposals_dir, settings.repo_root)
        if args.command == "proposal":
            _print(store.load(args.proposal_id).to_dict())
            return 0
        if args.command == "apply":
            result = apply_proposal(
                store,
                args.proposal_id,
                args.digest,
                Path(settings.repo_root),
            )
            _print(asdict(result))
            return 0
    except (PatchValidationError, RagDependencyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 1


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    main()
