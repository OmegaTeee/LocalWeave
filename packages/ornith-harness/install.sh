#!/usr/bin/env zsh
# Put the ornith-harness command on PATH.
#
# The agent skills are not installed anywhere: .agents/skills/ at the repo root
# links to them, so only agents working in this repo see them.
set -euo pipefail

cd "${0:A:h}"
chmod +x harness.py
target="${HOME}/.local/bin/ornith-harness"

# A regular file here is a launcher from elsewhere (e.g. dotfiles). Keep it.
if [[ -e "${target}" && ! -L "${target}" ]]; then
  echo "kept existing launcher ${target}"
  exit 0
fi

mkdir -p "${target:h}"
ln -sfn "${PWD}/harness.py" "${target}"
echo "ornith-harness installed -> ${target}"
