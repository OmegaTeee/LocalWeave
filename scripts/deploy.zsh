#!/bin/zsh
# Deploy committed LocalWeave code to the live deploy tree and restart the router.
#
#   scripts/deploy.zsh [--dry-run] [--skip-tests] [--force]
#
# Steps:
#   1. fetch the deploy tree's origin (this repo) and fast-forward to origin/<branch>
#   2. reinstall the Python package only if pyproject.toml changed; npm ci in
#      bridge/ only if its lockfile changed
#   3. run the test suite against the deploy tree (skip with --skip-tests)
#   4. restart the router (launchd/install.zsh if the plist template changed,
#      otherwise launchctl kickstart -k) and wait up to 60s for /health
#   5. append "<utc-time> <old-sha> <new-sha> <status>" to deploy-history.log
#
# If tests or the health check fail, the deploy tree goes back to the old
# commit with `git reset --keep` (local config edits in the deploy tree are
# preserved) and the router is restarted on the old code. Exit status 1.
#
# Only committed code is deployed; uncommitted work in this repo is ignored.
#
# Environment overrides (mainly for testing):
#   LOCALWEAVE_DEPLOY_DIR  deploy tree            (default ~/.local/share/localweave)
#   LOCALWEAVE_STATE_DIR   history log directory  (default ~/.local/state/localweave)
#   LOCALWEAVE_LABEL       launchd label          (default com.localweave.router)
#   LOCALWEAVE_BRANCH      branch to deploy       (default main)
set -euo pipefail

DEPLOY_DIR="${LOCALWEAVE_DEPLOY_DIR:-$HOME/.local/share/localweave}"
STATE_DIR="${LOCALWEAVE_STATE_DIR:-$HOME/.local/state/localweave}"
LABEL="${LOCALWEAVE_LABEL:-com.localweave.router}"
BRANCH="${LOCALWEAVE_BRANCH:-main}"
HISTORY="$STATE_DIR/deploy-history.log"
PY="$DEPLOY_DIR/.venv/bin/python"
PLIST_TEMPLATE="launchd/com.localweave.router.plist.template"

DRY_RUN=0 SKIP_TESTS=0 FORCE=0 RESTARTED=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) print -r -- "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

log() { print -r -- "deploy: $*"; }
die() { print -r -- "deploy: ERROR: $*" >&2; exit 1; }
g() { git -C "$DEPLOY_DIR" "$@"; }

[[ -d "$DEPLOY_DIR/.git" ]] || die "$DEPLOY_DIR is not a git checkout"
[[ -x "$PY" ]] || die "missing virtualenv: $PY"
[[ "$(g symbolic-ref --short HEAD 2>/dev/null || true)" == "$BRANCH" ]] \
  || die "deploy tree is not on branch $BRANCH"

g fetch --quiet origin "$BRANCH"
OLD="$(g rev-parse HEAD)"
NEW="$(g rev-parse "origin/$BRANCH")"

if [[ "$OLD" == "$NEW" ]] && (( ! FORCE )); then
  log "already at ${NEW:0:7}; nothing to deploy (--force restarts anyway)"
  exit 0
fi
g merge-base --is-ancestor "$OLD" "$NEW" \
  || die "origin/$BRANCH (${NEW:0:7}) is not a fast-forward of ${OLD:0:7}; resolve manually"

# changed FROM TO PATH...: true if PATH differs between the two commits.
changed() {
  local from="$1" to="$2"; shift 2
  [[ "$from" == "$to" ]] && return 1
  g diff --quiet "$from" "$to" -- "$@" && return 1
  return 0
}

log "deploying ${OLD:0:7} -> ${NEW:0:7} into $DEPLOY_DIR"
g --no-pager log --oneline "$OLD..$NEW" | sed 's/^/  /'
dirty="$(g status --porcelain --untracked-files=no)"
if [[ -n "$dirty" ]]; then
  log "local edits in deploy tree (kept):"
  print -r -- "$dirty" | sed 's/^/  /'
fi

if (( DRY_RUN )); then
  changed "$OLD" "$NEW" pyproject.toml && log "would reinstall Python package (pyproject.toml changed)"
  changed "$OLD" "$NEW" bridge/package-lock.json && log "would run npm ci in bridge/"
  if changed "$OLD" "$NEW" "$PLIST_TEMPLATE"; then
    log "would re-run launchd/install.zsh (plist template changed)"
  else
    log "would kickstart $LABEL"
  fi
  (( SKIP_TESTS )) || log "would run tests"
  log "dry run: nothing changed"
  exit 0
fi

PORT=9100
if [[ -f "$DEPLOY_DIR/.env" ]]; then
  _p=$( { grep -E '^PORT=' "$DEPLOY_DIR/.env" | tail -n 1 | cut -d= -f2-; } || true )
  [[ "$_p" =~ ^[0-9]+$ ]] && PORT="$_p"
fi

record() {
  mkdir -p "$STATE_DIR"
  print -r -- "$(date -u +%Y-%m-%dT%H:%M:%SZ) $OLD $NEW $1" >> "$HISTORY"
}

# sync_deps FROM TO
sync_deps() {
  if changed "$1" "$2" pyproject.toml; then
    log "pyproject.toml changed; reinstalling"
    (cd "$DEPLOY_DIR" && "$PY" -m pip install --quiet -e ".[dev]")
  fi
  if changed "$1" "$2" bridge/package-lock.json; then
    log "bridge lockfile changed; npm ci"
    (cd "$DEPLOY_DIR/bridge" && npm ci --silent)
  fi
}

service_pid() {
  launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | awk '$1 == "pid" { print $3; exit }'
}

# restart FROM TO  (never fatal: the health check decides)
restart() {
  PRE_PID="$(service_pid)"
  if [[ "$LABEL" == com.localweave.router ]] && changed "$1" "$2" "$PLIST_TEMPLATE"; then
    log "plist template changed; re-running launchd/install.zsh"
    "$DEPLOY_DIR/launchd/install.zsh" >/dev/null 2>&1 || true
  else
    log "kickstarting $LABEL"
    launchctl kickstart -k "gui/$(id -u)/$LABEL" || true
  fi
}

# Healthy = a *new* process (pid changed since restart) answers /health.
# Without the pid check, the old process could answer while shutting down.
healthy() {
  local pid
  repeat 30; do
    pid="$(service_pid)"
    if [[ -n "$pid" && "$pid" != "${PRE_PID:-}" ]] \
       && curl -s -f -m 3 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

rollback() {
  log "FAILED ($1); rolling back to ${OLD:0:7}"
  g reset --quiet --keep "$OLD"
  sync_deps "$NEW" "$OLD"
  if (( RESTARTED )); then
    restart "$NEW" "$OLD"
    if healthy; then
      log "rolled back; router healthy on ${OLD:0:7}"
    else
      log "rolled back but router is NOT healthy; check $STATE_DIR/localweave.log"
    fi
  else
    log "rolled back before restart; router kept running ${OLD:0:7}"
  fi
  record "rolled-back:$1"
  exit 1
}

[[ "$OLD" == "$NEW" ]] || g merge --quiet --ff-only "$NEW"
sync_deps "$OLD" "$NEW"

if (( SKIP_TESTS )); then
  log "skipping tests (--skip-tests)"
elif "$PY" -c 'import pytest' 2>/dev/null; then
  log "running tests"
  # Run from an empty dir so Settings does not pick up the live deploy .env.
  scratch="$(mktemp -d -t localweave-deploy)"
  if (cd "$scratch" && "$PY" -m pytest -q -p no:cacheprovider \
        --rootdir "$DEPLOY_DIR" -c "$DEPLOY_DIR/pyproject.toml" "$DEPLOY_DIR/tests") \
        >"$scratch/pytest.log" 2>&1; then
    tail -n 1 "$scratch/pytest.log" | sed 's/^/  /'
    rm -rf "$scratch"
  else
    tail -n 20 "$scratch/pytest.log" >&2
    rm -rf "$scratch"
    rollback tests
  fi
else
  log "pytest not installed in deploy venv; skipping tests"
fi

RESTARTED=1
restart "$OLD" "$NEW"
healthy || rollback health
log "healthy on http://127.0.0.1:${PORT} at ${NEW:0:7}"
record ok
