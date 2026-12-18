#!/usr/bin/env python3
"""Link Hugging Face cache GGUF repos into LM Studio + llama.cpp router layouts.

Idempotent and safe: only creates/repoints/prunes symlinks it manages;
never modifies real files or directories.

- LM Studio:  ~/.lmstudio/models/<org>/<repo> -> HF snapshot dir
- llama.cpp:  ~/.llama-router/models/<repo>   -> HF snapshot dir
              (staging referenced by ~/.llama-router/presets.ini, which is
              the router's model/tuning source of truth)

Snapshot is resolved via refs/main when present, else newest snapshot dir.

Options:
  --dry-run          report only, change nothing
  --no-llama         skip the llama.cpp staging dir
  --restart-router   refresh the router when staging links or presets.ini
                     changed (reload endpoint first, restart fallback)
  --sync-opencode    keep providers.llamacpp.models in
                     ~/.config/opencode/opencode.json in sync with the
                     preset ids in ~/.llama-router/presets.ini (backs up
                     before writing; only that provider's models map)
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.request

HOME = pathlib.Path.home()
if os.environ.get("HUGGINGFACE_HUB_CACHE"):
    HF_HUB = pathlib.Path(os.environ["HUGGINGFACE_HUB_CACHE"])
elif os.environ.get("HF_HOME"):
    HF_HUB = pathlib.Path(os.environ["HF_HOME"]) / "hub"
else:
    HF_HUB = HOME / ".cache" / "huggingface" / "hub"

LM_MODELS = HOME / ".lmstudio" / "models"
LLAMA_MODELS = HOME / ".llama-router" / "models"
PRESETS_INI = HOME / ".llama-router" / "presets.ini"
PRESETS_HASH = HOME / ".llama-router" / ".presets.sha256"
OPENCODE_CFG = HOME / ".config" / "opencode" / "opencode.json"
ROUTER_LABEL = "com.localweave.llama-router"
ROUTER_RELOAD_URL = "http://127.0.0.1:9180/models?reload=1"


def resolve_snapshot(repo_dir):
    snaps = repo_dir / "snapshots"
    if not snaps.is_dir():
        return None
    ref = repo_dir / "refs" / "main"
    if ref.is_file():
        cand = snaps / ref.read_text().strip()
        if cand.is_dir():
            return cand
    dirs = [p for p in snaps.iterdir() if p.is_dir()]
    if not dirs:
        return None
    return max(dirs, key=lambda p: p.stat().st_mtime)


def has_gguf(snap):
    return any(
        p.suffix == ".gguf" and not p.name.startswith("mmproj")
        for p in snap.iterdir()
        if p.is_file() or p.is_symlink()
    )


def preset_ids_from_ini():
    """Public id per preset section: first alias if set, else section name."""
    if not PRESETS_INI.is_file():
        return []
    ids = []
    current = None
    for raw in PRESETS_INI.read_text().splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if current and current != "*":
                ids.append(current)
            current = line[1:-1].strip()
        elif current and "=" in line:
            key, _, val = line.partition("=")
            if key.strip().lower() == "alias" and val.strip():
                current = val.split(",")[0].strip()
    if current and current != "*":
        ids.append(current)
    return ids


def link(dest, target, dry_run, actions, label):
    if dest.is_symlink():
        if dest.resolve() == target.resolve():
            actions.append("ok      " + label)
            return
        if not dry_run:
            dest.unlink()
            dest.symlink_to(target, target_is_directory=True)
        actions.append("repoint " + label)
        return
    if dest.exists():
        actions.append("SKIP (real path exists) " + label)
        return
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(target, target_is_directory=True)
    actions.append("link    " + label)


def prune(root, dry_run, actions):
    if not root.is_dir():
        return
    for p in root.rglob("*"):
        if p.is_symlink() and str(HF_HUB) in os.readlink(p) and not p.exists():
            if not dry_run:
                p.unlink()
            actions.append("prune   dangling " + str(p))


def sync_opencode(dry_run, actions):
    if not OPENCODE_CFG.is_file():
        actions.append("opencode sync SKIP (no config)")
        return
    desired = preset_ids_from_ini()
    if not desired:
        # Fallback: derive from staging dir (embeddings excluded).
        if not LLAMA_MODELS.is_dir():
            actions.append("opencode sync SKIP (no presets.ini or staging)")
            return
        for p in sorted(LLAMA_MODELS.iterdir()):
            if not (p.is_symlink() or p.is_dir()):
                continue
            low = p.name.lower()
            if "embedding" in low or low.startswith("bge-"):
                continue
            desired.append(p.name)
    d = json.loads(OPENCODE_CFG.read_text())
    prov = d.setdefault("providers", {}).setdefault("llamacpp", {
        "name": "llama.cpp (local router)",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:9180/v1"},
    })
    cur = prov.get("models") or {}
    new = {mid: cur.get(mid) or {"name": mid} for mid in desired}
    if new == cur:
        actions.append("opencode sync: no changes (%d models)" % len(new))
        return
    if not dry_run:
        bak = HOME / ".llama-router" / "opencode.json.bak"
        bak.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(OPENCODE_CFG, bak)
        prov["models"] = new
        OPENCODE_CFG.write_text(json.dumps(d, indent=2) + "\n")
    actions.append("opencode sync: %d models (was %d)%s"
                   % (len(new), len(cur), " [dry-run]" if dry_run else ""))


def refresh_router(actions):
    try:
        with urllib.request.urlopen(ROUTER_RELOAD_URL, timeout=15) as r:
            if r.status == 200:
                actions.append("router reload (no restart): ok")
                return
    except Exception:
        pass
    r = subprocess.run(
        ["launchctl", "kickstart", "-k",
         "gui/%d/%s" % (os.getuid(), ROUTER_LABEL)],
        capture_output=True, text=True)
    actions.append("router restart via launchd: %s"
                   % ("ok" if r.returncode == 0 else "FAILED"))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-llama", action="store_true",
                    help="only link into LM Studio, skip llama.cpp staging dir")
    ap.add_argument("--restart-router", action="store_true",
                    help="refresh router (reload, else restart) if staging or presets.ini changed")
    ap.add_argument("--sync-opencode", action="store_true",
                    help="sync providers.llamacpp.models in OpenCode config from presets.ini")
    args = ap.parse_args()

    if not HF_HUB.is_dir():
        print("HF hub not found: %s" % HF_HUB)
        return 1

    actions = []
    for repo_dir in sorted(HF_HUB.glob("models--*")):
        rest = repo_dir.name[len("models--"):]
        if "--" not in rest:
            continue
        org, repo = rest.split("--", 1)
        snap = resolve_snapshot(repo_dir)
        if snap is None or not has_gguf(snap):
            continue
        link(LM_MODELS / org / repo, snap, args.dry_run, actions,
             "lmstudio %s/%s" % (org, repo))
        if not args.no_llama:
            name = repo
            existing = LLAMA_MODELS / name
            if existing.is_symlink():
                try:
                    owner = existing.resolve().parent.parent.name
                except OSError:
                    owner = None
                if owner != repo_dir.name:
                    name = "%s--%s" % (org, repo)
                    existing = LLAMA_MODELS / name
            link(existing, snap, args.dry_run, actions, "llama    %s" % name)

    prune(LM_MODELS, args.dry_run, actions)
    if not args.no_llama:
        prune(LLAMA_MODELS, args.dry_run, actions)

    changed_llama = any(
        (a.startswith(("link", "repoint")) and "llama" in a)
        or (a.startswith("prune") and ".llama-router" in a)
        for a in actions)

    ini_changed = False
    if PRESETS_INI.is_file():
        h = hashlib.sha256(PRESETS_INI.read_bytes()).hexdigest()
        try:
            old = PRESETS_HASH.read_text().strip()
        except OSError:
            old = None
        ini_changed = old is not None and old != h
        if not args.dry_run and old != h:
            PRESETS_HASH.write_text(h + "\n")

    if args.sync_opencode and not args.no_llama:
        sync_opencode(args.dry_run, actions)
    if args.restart_router and (changed_llama or ini_changed) and not args.dry_run:
        refresh_router(actions)

    for a in actions:
        print(a)
    print("done: %d actions (%s)" % (len(actions), "dry-run" if args.dry_run else "applied"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
