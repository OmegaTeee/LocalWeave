# Shared alias resolution for load-model.sh / unload-model.sh.
# Sourced, not executed. Accepts a short alias or a full preset id.
# Returns the router alias (presets.ini `alias =` values route directly).

resolve_model_id() {
  case "$1" in
    qwopus|qwopus-coder|coder)   echo "qwopus" ;;
    ornith)                      echo "ornith" ;;
    qwen4|qwen-mtp|qwen35)       echo "qwen4" ;;
    lfm2|moe)                    echo "lfm2" ;;
    lfm26|lfm2.6b)               echo "lfm26" ;;
    daemon|lfmtool|tool1b)       echo "daemon" ;;
    nemotron|bolt)               echo "nemotron" ;;
    deepseek|ds-distill)         echo "deepseek" ;;
    *)                           echo "$1" ;;
  esac
}

list_preset_ids() {
  local dir ini
  dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
  ini="$dir/presets.ini"
  [ -f "$ini" ] || return 1
  sed -n 's/^\[\([^]]*\)\].*/\1/p' "$ini" | grep -v '^\*$'
}
