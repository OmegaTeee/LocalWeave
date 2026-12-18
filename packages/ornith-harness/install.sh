#!/usr/bin/env zsh
# Install ornith-harness: symlink CLI + skills into global agent skill dirs.
set -euo pipefail

cd "${0:A:h}"
REPO_ROOT="${PWD:h:h}"

link_skill() {
  local name="$1" dest="$2"
  mkdir -p "${dest:h}"
  ln -sfn "${PWD}/skills/${name}" "${dest}"
  echo "linked ${dest} -> skills/${name}"
}

for d in "${HOME}/.claude/skills" "${HOME}/.agents/skills"; do
  link_skill ornith-memory "${d}/ornith-memory"
  link_skill ornith-rag "${d}/ornith-rag"
  link_skill ornith-docs "${d}/ornith-docs"
done

mkdir -p "${HOME}/.local/bin"
ln -sfn "${PWD}/harness.py" "${HOME}/.local/bin/ornith-harness"
chmod +x harness.py
echo "ornith-harness installed -> ~/.local/bin/ornith-harness"
echo "repo root for docs inventory: ${REPO_ROOT}"
