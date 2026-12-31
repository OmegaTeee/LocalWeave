#!/usr/bin/env python3
"""Ornith harness: grounded Q&A over memory + RAG + docs, synthesized by Ornith.

Deterministic evidence gathering (this script does the tool calls), Ornith
only synthesizes. Backends over HTTP:
  - Session memory: LocalWeave REST POST /sessions/search (:9100)
  - RAG:            LocalWeave MCP proxy qwenstack-rag (rag_search/rag_status)
  - Docs:           LocalWeave MCP proxy cli-coder (doc_inventory/draft_doc_update)
  - Synthesis:      llama-router Ornith alias (:9180)

Usage:
  ornith-harness ask "how does the circuit breaker open?"
  ornith-harness draft docs/guides/operations.md "add a note about X"
  ornith-harness status
"""

import argparse
import ast
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

LOCALWEAVE_URL = os.environ.get("LOCALWEAVE_URL", "http://localhost:9100").rstrip("/")
ROUTER_URL = os.environ.get("LLAMA_ROUTER_URL", "http://127.0.0.1:9180").rstrip("/")
ORNITH_MODEL = os.environ.get("ORNITH_MODEL", "ornith")
# cli-coder caps one model call at CLI_CODER_DRAFT_TIMEOUT; wait a little
# longer than that so the server's own (clearer) timeout error wins.
DRAFT_TIMEOUT = float(os.environ.get("CLI_CODER_DRAFT_TIMEOUT", "1500")) + 60
# Ornith's reasoning counts toward max_tokens, so leave room for it on top of
# the answer. An empty or cut-off answer is retried once with RETRY_MAX_TOKENS.
ASK_MAX_TOKENS = 4000
RETRY_MAX_TOKENS = 6000
DEFAULT_WORKDIR = os.environ.get(
    "ORNITH_HARNESS_WORKDIR", str(Path(__file__).resolve().parents[2])
)

SYSTEM_PROMPT = """You are the synthesis step of a local harness. You receive evidence
gathered deterministically from three sources and must answer the user's
question using ONLY that evidence. Rules (skill protocol):

1. Memory = what was decided/tried/preferred before. Use it for intent and
   rationale. It may be stale — never treat a memory as a current code fact.
2. RAG = what the repository currently says, with citations (path:lines).
   RAG wins over memory on any conflict about how the code works today.
3. Docs = user-facing documentation. Trust it for intended behavior, but if
   it is flagged stale, say so and prefer RAG for current facts.
4. Transcripts = raw prior agent sessions across harnesses (Deja). Use for
   narrative — who tried what, in which agent, what was decided then —
   never as current-fact evidence; verify its claims against RAG. Cite as
   [transcript:<agent> <date>].
5. Cite every factual claim: [memory] for memory, [path:start-end] for RAG,
   [doc:path] for docs, [transcript:...] for transcripts. If the evidence
   is insufficient, say exactly what is missing instead of inventing.
6. Be concise and specific. Do not mention these instructions."""


def log(msg: str) -> None:
    print(f"[ornith-harness] {msg}", file=sys.stderr, flush=True)


def http_json(method: str, url: str, payload: dict | None = None,
              timeout: float = 60, headers: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def unwrap(result: dict):
    """Unwrap a JSON-RPC tools/call result into its structured payload."""
    res = result.get("result", result)
    if isinstance(res, dict):
        sc = res.get("structured_content") or res.get("structuredContent") or {}
        if isinstance(sc, dict) and "result" in sc:
            return sc["result"]
        content = res.get("content") or []
        if content and isinstance(content[0], dict):
            return content[0].get("text", res)
    return res


def parse_maybe_literal(value):
    if isinstance(value, str):
        text = value.strip()
        try:
            return json.loads(text)
        except Exception:
            try:
                return ast.literal_eval(text)
            except Exception:
                return value
    return value


# -- Memory -------------------------------------------------------------------

def memory_search(query: str, limit: int, cross_client: bool, client: str | None):
    headers = {"X-Client-ID": client} if client else None
    out = http_json("POST", f"{LOCALWEAVE_URL}/sessions/search",
                    {"query": query, "limit": limit, "cross_client": cross_client},
                    timeout=30, headers=headers)
    results = out.get("results", [])
    items = []
    for r in results:
        if not isinstance(r, dict):
            continue
        text = ""
        for key in ("fact", "content", "text", "snippet", "value"):
            if isinstance(r.get(key), str) and r[key].strip():
                text = r[key].strip()
                break
        items.append({
            "text": text[:400],
            "session_id": r.get("session_id") or r.get("sessionId"),
            "tags": r.get("tags"),
            "score": r.get("score", r.get("relevance_score")),
        })
    return items


# -- RAG ----------------------------------------------------------------------

def server_status(name: str) -> str | None:
    try:
        out = http_json("GET", f"{LOCALWEAVE_URL}/servers", timeout=15)
    except Exception:
        return None
    servers = out.get("servers", out)
    if isinstance(servers, dict):
        entry = servers.get(name) or {}
        return entry.get("status")
    for s in servers or []:
        if isinstance(s, dict) and s.get("name") == name:
            return s.get("status")
    return None


def ensure_rag() -> bool:
    status = server_status("qwenstack-rag")
    if status == "running":
        return True
    log("qwenstack-rag not running; starting via LocalWeave API")
    try:
        http_json("POST", f"{LOCALWEAVE_URL}/servers/qwenstack-rag/start", {}, timeout=90)
        return server_status("qwenstack-rag") == "running"
    except Exception as exc:
        log(f"RAG start failed: {exc}")
        return False


def mcp_call(server: str, tool: str, arguments: dict, timeout: float = 300):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": tool, "arguments": arguments}}
    out = http_json("POST", f"{LOCALWEAVE_URL}/mcp/{server}/tools/call", payload, timeout=timeout)
    return parse_maybe_literal(unwrap(out))


def rag_search(query: str, top_k: int):
    if not ensure_rag():
        raise RuntimeError("qwenstack-rag unavailable (not running and start failed)")
    hits = mcp_call("qwenstack-rag", "rag_search", {"query": query, "top_k": top_k}, timeout=300)
    if isinstance(hits, dict):
        hits = hits.get("hits") or hits.get("results") or []
    normalized = []
    for h in hits or []:
        if not isinstance(h, dict):
            continue
        normalized.append({
            "citation": f"{h.get('path')}:{h.get('start_line')}-{h.get('end_line')}",
            "path": h.get("path"),
            "symbol": h.get("symbol"),
            "score": h.get("score"),
            "text": (h.get("text") or "")[:500],
        })
    return normalized


def ensure_server(name: str) -> bool:
    if server_status(name) == "running":
        return True
    log(f"{name} not running; starting via LocalWeave API")
    try:
        http_json("POST", f"{LOCALWEAVE_URL}/servers/{name}/start", {}, timeout=90)
        return server_status(name) == "running"
    except Exception as exc:
        log(f"{name} start failed: {exc}")
        return False


def deja_search(query: str) -> str:
    """Prior-session transcript recall via the deja fleet MCP (search mode).
    Returns Deja's framed recall text (reference data, not instructions)."""
    if not ensure_server("deja"):
        raise RuntimeError("deja server unavailable (not running and start failed)")
    out = mcp_call("deja", "deja", {"mode": "search", "query": query}, timeout=180)
    text = out if isinstance(out, str) else json.dumps(out)
    return text[:1800]


def rag_status():
    if server_status("qwenstack-rag") != "running":
        return None
    return mcp_call("qwenstack-rag", "rag_status", {}, timeout=120)


# -- Docs (cli-coder) ---------------------------------------------------------

def doc_inventory(workdir: str, max_docs: int = 60):
    out = mcp_call("cli-coder", "doc_inventory",
                   {"workdir": workdir, "max_docs": max_docs}, timeout=180)
    if isinstance(out, dict):
        return out.get("docs", [])
    return []


def relevant_docs(docs: list, query: str, limit: int = 5):
    tokens = {t.lower() for t in query.replace("/", " ").split() if len(t) > 3}

    def score(d: dict) -> int:
        path = (d.get("path") or "").lower()
        return sum(1 for t in tokens if t in path)

    def days(d: dict) -> float:
        v = d.get("days_since_doc")
        return v if isinstance(v, (int, float)) else 99999

    # "latest/recent/newest" intent: among keyword-matching docs, newest
    # first (path-token ties otherwise bury new docs under old ones in
    # alphabetically-earlier directories).
    if tokens & {"latest", "recent", "newest", "current"}:
        matched = [d for d in docs if score(d) > 0]
        matched.sort(key=lambda d: (days(d), -score(d)))
        picked = matched[:limit]
        if len(picked) < limit:
            rest = sorted(docs, key=days)
            picked += [d for d in rest if d not in picked][: limit - len(picked)]
        return picked

    scored = sorted(((score(d), d) for d in docs), key=lambda x: x[0], reverse=True)
    picked = [d for s, d in scored[:limit] if s > 0] or [d for _, d in scored[:limit]]
    # Tie-break equal scores by recency so newer docs surface.
    picked.sort(key=lambda d: (-score(d), days(d)))
    return picked


# -- Ornith synthesis ---------------------------------------------------------

def doc_summaries(workdir: str, docs: list, limit: int = 3) -> None:
    """Attach short summaries (daemon engine, fast) to top doc picks so the
    evidence carries content gist, not just path/staleness metadata."""
    for d in docs[:limit]:
        path = d.get("path")
        if not path:
            continue
        try:
            out = mcp_call("cli-coder", "summarize_file", {
                "path": path, "workdir": workdir,
                "max_sentences": 2, "engine": "daemon",
            }, timeout=90)
            if isinstance(out, dict) and isinstance(out.get("summary"), str):
                d["_summary"] = out["summary"][:300]
        except Exception as exc:
            log(f"doc summary skipped for {path}: {exc}")


def ornith_chat(system: str, user: str, max_tokens: int = ASK_MAX_TOKENS,
                timeout: float = 300) -> tuple[str, bool]:
    """Return (answer, cut_off); cut_off means it hit max_tokens."""
    out = http_json("POST", f"{ROUTER_URL}/v1/chat/completions", {
        "model": ORNITH_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.3,
        "max_tokens": max_tokens,
    }, timeout=timeout)
    choice = out["choices"][0]
    answer = (choice["message"].get("content") or "").strip()
    return answer, choice.get("finish_reason") == "length"


def synthesize(user_prompt: str, max_tokens: int) -> tuple[str, bool]:
    """Ask Ornith, retrying once if the call fails or the answer is unusable.

    Raises only if both calls fail. Keeps the first answer, even a cut-off
    one, when the retry gives nothing better.
    """
    try:
        answer, cut_off = ornith_chat(SYSTEM_PROMPT, user_prompt, max_tokens)
    except Exception as exc:
        log(f"synthesis failed ({exc}); retrying")
        return ornith_chat(SYSTEM_PROMPT, user_prompt, max_tokens)
    if answer and not cut_off:
        return answer, False
    retry_tokens = max(RETRY_MAX_TOKENS, max_tokens * 3 // 2)
    log(f"answer {'cut off' if cut_off else 'empty'} at max_tokens={max_tokens}; "
        f"retrying with {retry_tokens}")
    try:
        retry, retry_cut_off = ornith_chat(SYSTEM_PROMPT, user_prompt, retry_tokens)
    except Exception as exc:
        log(f"retry failed ({exc})")
        return answer, cut_off
    return (retry, retry_cut_off) if retry else (answer, cut_off)


def ornith_loaded() -> bool | None:
    try:
        out = http_json("GET", f"{ROUTER_URL}/models", timeout=10)
    except Exception:
        return None
    for m in out.get("data", []):
        aliases = m.get("aliases") or []
        if ORNITH_MODEL in aliases or m.get("id") == ORNITH_MODEL:
            status = m.get("status")
            value = status.get("value") if isinstance(status, dict) else status
            return value == "loaded"
    return None


def cli_coder_stdio_call(tool: str, arguments: dict,
                         timeout: float = DRAFT_TIMEOUT):
    """Direct stdio JSON-RPC to cli-coder (bypasses the fleet proxy's 30s
    bridge timeout, which Ornith-backed drafting routinely exceeds)."""
    repo = Path(__file__).resolve().parents[2]
    server = repo / "packages" / "cli-coder-mcp" / "server.py"
    venv_candidates = [
        repo / ".venv" / "bin" / "python",
        Path.home() / ".local" / "share" / "localweave" / ".venv" / "bin" / "python",
    ]
    py = next((str(p) for p in venv_candidates if p.exists()), sys.executable)
    env = dict(os.environ, LLAMA_ROUTER_URL=ROUTER_URL)
    proc = subprocess.Popen([py, str(server)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1, env=env)
    responses: dict[int, dict] = {}
    lock = threading.Lock()
    stderr_tail: list[str] = []

    def err_reader() -> None:
        try:
            for line in proc.stderr:  # type: ignore[union-attr]
                stderr_tail.append(line.rstrip())
                del stderr_tail[:-20]
        except Exception:
            pass

    threading.Thread(target=err_reader, daemon=True).start()

    def reader() -> None:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "id" in msg:
                with lock:
                    responses[msg["id"]] = msg

    threading.Thread(target=reader, daemon=True).start()

    def call(cid: int, method: str, params: dict):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": cid, "method": method, "params": params}) + "\n")
        proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            with lock:
                if cid in responses:
                    return responses[cid]
            time.sleep(0.1)
        rc = proc.poll()
        tail = stderr_tail[-1] if stderr_tail else ""
        raise TimeoutError(
            f"cli-coder {method} timed out after {timeout}s "
            f"(rc={rc}, server={server}, py={py}, last_stderr={tail!r})"
        )

    try:
        call(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "ornith-harness", "version": "0.1"}})
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.flush()
        result = call(2, "tools/call", {"name": tool, "arguments": arguments})
        return parse_maybe_literal(unwrap(result))
    finally:
        proc.terminate()


def transcript_path() -> Path:
    override = os.environ.get("ORNITH_HARNESS_TRANSCRIPT")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".localweave/ornith-harness/transcripts.jsonl"


def log_transcript(entry: dict, enabled: bool = True) -> None:
    if not enabled:
        return
    try:
        path = transcript_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        full = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), **entry}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(full) + "\n")
    except Exception as exc:
        log(f"transcript write failed: {exc}")


# -- Commands -----------------------------------------------------------------

def evidence_block(memory_items, rag_hits, docs, notes: list[str],
                   transcripts: str = "") -> str:
    parts = []
    if memory_items:
        lines = ["MEMORY EVIDENCE (prior decisions/history; may be stale):"]
        for i, m in enumerate(memory_items, 1):
            meta = f"session={m.get('session_id')} tags={m.get('tags')} score={m.get('score')}"
            lines.append(f"{i}. {m['text']}  [{meta}]")
        parts.append("\n".join(lines))
    else:
        parts.append("MEMORY EVIDENCE: none found.")
    if rag_hits:
        lines = ["RAG EVIDENCE (current repo content, cite as [path:start-end]):"]
        for h in rag_hits:
            lines.append(f"- [{h['citation']}] score={h.get('score')} symbol={h.get('symbol')}\n  {h['text'][:350]}")
        parts.append("\n".join(lines))
    else:
        parts.append("RAG EVIDENCE: none found.")
    if transcripts:
        parts.append("TRANSCRIPT EVIDENCE (raw prior agent sessions via Deja; "
                     "narrative only — verify facts against RAG):\n" + transcripts)
    else:
        parts.append("TRANSCRIPT EVIDENCE: none found.")
    if docs:
        lines = ["DOCS EVIDENCE (living documentation; stale flags matter):"]
        for d in docs:
            line = (f"- [doc:{d.get('path')}] stale={d.get('stale')} "
                    f"days_since_doc={d.get('days_since_doc')} size={d.get('size_bytes')}")
            if d.get("_summary"):
                line += f"\n  summary: {d['_summary']}"
            lines.append(line)
        parts.append("\n".join(lines))
    else:
        parts.append("DOCS EVIDENCE: none matched.")
    if notes:
        parts.append("UNAVAILABLE SOURCES:\n" + "\n".join(f"- {n}" for n in notes))
    return "\n\n".join(parts)


# -- Clean workflow (plan/act modes) ------------------------------------------
#
# plan (default): inventory + picklist -> plan JSON. Never mutates.
# act (explicit): executes an approved plan after revalidation, with
# --dry-run to preview the exact commands. Mirrors the plan/build agent
# split: proposals are cheap, execution is a deliberate switch.

ARCHIVE_PREFIXES = ("docs/architecture/", "docs/superpowers/")


def serena_binary() -> str | None:
    found = shutil.which("serena")
    if found:
        return found
    candidate = Path.home() / ".local/bin/serena"
    return str(candidate) if candidate.exists() else None


def serena_python() -> str | None:
    binary = serena_binary()
    if binary:
        py = Path(os.path.realpath(binary)).parent / "python"
        if py.exists():
            return str(py)
    return None


def fleet_serena_projects() -> dict[str, str]:
    repo = Path(__file__).resolve().parents[2]
    # Real fleet config is gitignored; look in-repo first, then the deploy tree.
    candidates = [
        repo / "configs" / "mcp-servers.json",
        Path.home() / ".local" / "share" / "localweave" / "configs" / "mcp-servers.json",
    ]
    projects: dict[str, str] = {}
    cfg = None
    for cfg_path in candidates:
        try:
            cfg = json.loads(cfg_path.read_text())
            break
        except Exception:
            continue
    if cfg is None:
        return projects
    for name, entry in (cfg.get("servers") or {}).items():
        if not name.startswith("serena-") or not isinstance(entry, dict):
            continue
        args = entry.get("args") or []
        project = None
        for i, a in enumerate(args):
            if a == "--project" and i + 1 < len(args):
                project = args[i + 1]
            elif isinstance(a, str) and a.startswith("--project="):
                project = a.split("=", 1)[1]
        if project:
            projects[name.removeprefix("serena-")] = project
    return projects


def parse_serena_project_yml(project_dir: Path) -> dict:
    info: dict = {"exists": False, "languages": [], "ignored_paths": 0,
                  "memories": [], "cache_bytes": 0, "index_age_days": None}
    mem_dir = project_dir / ".serena/memories"
    cache_dir = project_dir / ".serena/cache"
    if mem_dir.is_dir():
        info["memories"] = sorted(p.name for p in mem_dir.glob("*.md"))
    if cache_dir.is_dir():
        total, newest = 0, 0.0
        for p in cache_dir.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                    total += st.st_size
                    newest = max(newest, st.st_mtime)
                except OSError:
                    pass
        info["cache_bytes"] = total
        if newest:
            info["index_age_days"] = round((time.time() - newest) / 86400, 1)
    yml = project_dir / ".serena/project.yml"
    if not yml.is_file():
        return info
    info["exists"] = True
    section = None
    for line in yml.read_text(errors="ignore").splitlines():
        stripped = line.strip()
        if stripped.startswith("language_servers:") or stripped.startswith("languages:"):
            section = "languages"
            continue
        if stripped.startswith("ignored_paths:"):
            section = "ignored"
            continue
        if section and stripped and line[:1] not in (" ", "\t", "-"):
            section = None
        if section and stripped.startswith("-"):
            value = stripped[1:].strip().strip("'\"")
            if section == "languages":
                info["languages"].append(value)
            else:
                info["ignored_paths"] += 1
    return info


def adapter_check() -> dict:
    py = serena_python()
    if not py:
        return {"registered": None, "error": "serena venv python not found"}
    snippet = (
        "import json\n"
        "from solidlsp.ls_config import LanguageServerRegistry\n"
        "reg = LanguageServerRegistry.get_instance()\n"
        "out = {'shell_registered': 'shell' in reg.get_keys()}\n"
        "if out['shell_registered']:\n"
        "    ls = reg.resolve('shell')\n"
        "    out['matcher'] = sorted(ls.get_source_fn_matcher().file_extensions)\n"
        "    out['implementation'] = ls.get_ls_class().__name__\n"
        "print(json.dumps(out))\n"
    )
    try:
        proc = subprocess.run([py, "-c", snippet], capture_output=True, text=True, timeout=120)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        parsed = json.loads(lines[-1]) if lines else {}
        return {"registered": bool(parsed.get("shell_registered")),
                "matcher": parsed.get("matcher"),
                "implementation": parsed.get("implementation"), "python": py}
    except Exception as exc:
        return {"registered": None, "error": str(exc)}


def serena_health(binary: str | None, pdir: Path) -> dict:
    if not binary:
        return {"status": "no-binary", "seconds": 0}
    t0 = time.time()
    try:
        proc = subprocess.run([binary, "project", "health-check", str(pdir)],
                              capture_output=True, text=True, timeout=300)
        combined = (proc.stdout or "") + (proc.stderr or "")
        ok = proc.returncode == 0 and ("Health check passed" in combined or "✅" in combined)
        return {"status": "pass" if ok else "fail", "seconds": round(time.time() - t0, 1)}
    except Exception as exc:
        return {"status": f"error: {exc}", "seconds": round(time.time() - t0, 1)}


def cmd_serena(args) -> int:
    binary = serena_binary()
    version = None
    if binary:
        try:
            v = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30)
            text = (v.stdout or v.stderr).strip()
            version = text.splitlines()[0] if text else None
        except Exception:
            pass
    fleet_projects = fleet_serena_projects()
    if args.projects:
        projects = {}
        for spec in args.projects:
            p = Path(spec).expanduser()
            if p.is_dir():
                projects[p.name] = str(p)
            elif spec in fleet_projects or spec.lower() in fleet_projects:
                key = spec if spec in fleet_projects else spec.lower()
                projects[key] = fleet_projects[key]
            else:
                projects[spec] = str(Path.home() / "workspaces" / spec)
    else:
        projects = fleet_projects
    fleet_status: dict[str, str | None] = {}
    try:
        out = http_json("GET", f"{LOCALWEAVE_URL}/servers", timeout=15)
        servers = out.get("servers", out)
        if isinstance(servers, dict):
            fleet_status = {k: (v or {}).get("status") for k, v in servers.items()
                            if k.startswith("serena-")}
        elif isinstance(servers, list):
            fleet_status = {s.get("name"): s.get("status") for s in servers
                            if isinstance(s, dict) and str(s.get("name", "")).startswith("serena-")}
    except Exception:
        pass

    rows = []
    for name in sorted(projects):
        pdir = Path(projects[name]).expanduser()
        row = {"name": name, "path": str(pdir),
               "fleet_status": fleet_status.get(f"serena-{name}"),
               **parse_serena_project_yml(pdir)}
        if args.health:
            row["health"] = serena_health(binary, pdir)
        rows.append(row)
    adapter = adapter_check()
    report = {"serena_binary": binary, "version": version, "adapter": adapter, "projects": rows}
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"serena: {version} ({binary})")
        if adapter.get("registered"):
            print(f"shell adapter: registered matcher={adapter.get('matcher')} "
                  f"impl={adapter.get('implementation')}")
        elif adapter.get("registered") is False:
            print("shell adapter: NOT REGISTERED — reinstall: uv pip install --python "
                  "<serena-venv-python> ~/workspaces/dotfiles/scripts/serena-shell-adapter")
        else:
            print(f"shell adapter: unknown ({adapter.get('error')})")
        for r in rows:
            cache_mb = round(r["cache_bytes"] / 1e6, 1)
            health = (f" health={r['health']['status']} ({r['health']['seconds']}s)"
                      if "health" in r else "")
            print(f"{r['name']}: fleet={r['fleet_status']} ls={r['languages']} "
                  f"ignored={r['ignored_paths']} cache={cache_mb}MB "
                  f"index_age={r['index_age_days']}d memories={len(r['memories'])}{health}")
            if not r["exists"]:
                print(f"  ! no .serena/project.yml at {r['path']}")
    return 0


def plans_dir() -> Path:
    return Path.home() / ".localweave/ornith-harness/plans"


def config_path() -> Path:
    return Path.home() / ".localweave/ornith-harness/config.json"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text())
    except Exception:
        return {}


def set_persistent_mode(mode: str) -> None:
    path = config_path()
    cfg = load_config()
    cfg["mode"] = mode
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def effective_mode(cli_mode: str | None = None) -> str:
    if cli_mode:
        return cli_mode
    env = os.environ.get("ORNITH_HARNESS_MODE")
    if env in ("plan", "act"):
        return env
    cfg = load_config().get("mode")
    return cfg if cfg in ("plan", "act") else "plan"


def git_out(workdir: str, argv: list[str]) -> str:
    try:
        proc = subprocess.run(["git", *argv], cwd=workdir, capture_output=True,
                              text=True, timeout=120)
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def tracked_set(workdir: str) -> set[str]:
    return {line.strip() for line in git_out(workdir, ["ls-files"]).splitlines() if line.strip()}


def inbound_links(workdir: str, relpath: str) -> list[str]:
    hits = git_out(workdir, ["grep", "-l", "-F", "--", relpath]).splitlines()
    return sorted({h.strip() for h in hits if h.strip() and h.strip() != relpath})


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_selection(spec: str, count: int) -> list[int]:
    picked: set[int] = set()
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if tok == "all":
            return list(range(1, count + 1))
        if "-" in tok:
            lo_s, _, hi_s = tok.partition("-")
            lo, hi = int(lo_s), int(hi_s)
            if not (1 <= lo <= hi <= count):
                raise ValueError(f"range out of bounds: {tok}")
            picked.update(range(lo, hi + 1))
        elif tok.isdigit():
            n = int(tok)
            if not (1 <= n <= count):
                raise ValueError(f"selection out of bounds: {tok}")
            picked.add(n)
        else:
            raise ValueError(f"unparseable selection token: {tok!r}")
    return sorted(picked)


def cmd_mode(args) -> int:
    if args.value:
        set_persistent_mode(args.value)
        print(f"mode set to {args.value} (persistent in {config_path()})")
        if args.value == "act":
            print("WARNING: act mode can execute approved clean plans. "
                  "It auto-reverts to plan after an execution.", file=sys.stderr)
        return 0
    print(json.dumps({
        "effective": effective_mode(),
        "config": load_config().get("mode"),
        "env": os.environ.get("ORNITH_HARNESS_MODE"),
    }, indent=2))
    return 0


def cmd_clean(args) -> int:
    if args.execute:
        return clean_execute(args)
    workdir = str(Path(args.workdir).expanduser().resolve())
    try:
        docs = doc_inventory(workdir, max_docs=300)
    except Exception as exc:
        print(f"doc inventory failed: {exc}", file=sys.stderr)
        return 1
    candidates = []
    for d in docs:
        days = d.get("days_since_doc")
        if not isinstance(days, (int, float)) or days < args.min_days:
            continue
        path = d.get("path") or ""
        if not args.include_archives and any(path.startswith(p) for p in ARCHIVE_PREFIXES):
            continue
        candidates.append(d)
    candidates.sort(key=lambda d: d.get("days_since_doc", 0), reverse=True)
    if not candidates:
        print(f"no stale living docs >= {args.min_days} days in {workdir}")
        return 0

    tracked = tracked_set(workdir)
    print(f"Stale docs >= {args.min_days}d in {workdir} "
          f"({len(candidates)}; plan mode — nothing will be deleted):\n")
    for i, d in enumerate(candidates, 1):
        path = d.get("path")
        inb = inbound_links(workdir, path) if path else []
        d["_inbound"] = inb
        print(f"{i:>3}. {d.get('days_since_doc')}d  {d.get('size_bytes', '?'):>6}B  "
              f"links={len(inb)}  {path}")
    print("\nArchives (docs/architecture, docs/superpowers) excluded; "
          "pass --include-archives to list them too.")
    try:
        spec = args.select or input(
            "\nSelect numbers (e.g. 1,3,5-8), 'all', or 'q' to quit: ").strip()
    except EOFError:
        print("\naborted (no input)")
        return 1
    if not spec or spec.lower() == "q":
        print("aborted — no plan written")
        return 1
    try:
        picked_idx = parse_selection(spec, len(candidates))
    except ValueError as exc:
        print(f"invalid selection: {exc}", file=sys.stderr)
        return 1
    if not picked_idx:
        print("aborted — empty selection")
        return 1

    files = []
    for i in picked_idx:
        d = candidates[i - 1]
        rel = d["path"]
        abs_path = Path(workdir) / rel
        files.append({
            "path": rel,
            "days_since_doc": d.get("days_since_doc"),
            "size_bytes": d.get("size_bytes"),
            "sha256": file_sha256(abs_path),
            "tracked": rel in tracked,
            "inbound": d.get("_inbound", []),
        })
        print(f"\nselected: {rel} ({d.get('days_since_doc')}d, tracked={rel in tracked})")
        for link in d.get("_inbound", []):
            print(f"  linked from: {link}")

    plan_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-clean"
    plan = {
        "id": plan_id,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "workdir": workdir,
        "min_days": args.min_days,
        "include_archives": args.include_archives,
        "status": "planned",
        "files": files,
    }
    plans_dir().mkdir(parents=True, exist_ok=True)
    plan_path = plans_dir() / f"{plan_id}.json"
    plan_path.write_text(json.dumps(plan, indent=2) + "\n")
    log_transcript({"kind": "clean-plan", "plan": plan_id,
                    "files": [f["path"] for f in files]})
    print(f"\nplan written: {plan_path}")
    print("next: ornith-harness mode act   (or pass --mode act below)")
    print(f"      ornith-harness clean --execute {plan_id} --dry-run   # preview exact commands")
    print(f"      ornith-harness clean --execute {plan_id}             # execute (asks first)")
    return 0


def load_plan(plan_id: str) -> Path | None:
    exact = plans_dir() / f"{plan_id}.json"
    if exact.is_file():
        return exact
    matches = sorted(plans_dir().glob(f"{plan_id}*.json")) if plans_dir().is_dir() else []
    return matches[0] if matches else None


def clean_execute(args) -> int:
    plan_path = load_plan(args.execute)
    if plan_path is None:
        print(f"plan not found: {args.execute} (looked in {plans_dir()})", file=sys.stderr)
        return 1
    plan = json.loads(plan_path.read_text())
    if plan.get("status") == "executed":
        print(f"plan {plan['id']} already executed; refusing to run twice", file=sys.stderr)
        return 1
    mode = effective_mode(args.mode)
    if mode != "act" and not args.dry_run:
        print(f"refusing to execute in mode={mode!r}. Switch explicitly:\n"
              f"  ornith-harness mode act\n"
              f"  ornith-harness clean --execute {plan['id']} --dry-run", file=sys.stderr)
        return 1

    workdir = plan["workdir"]
    try:
        live = {d.get("path"): d for d in doc_inventory(workdir, max_docs=300)}
    except Exception:
        live = {}
    valid, problems = [], []
    for f in plan["files"]:
        rel = f["path"]
        abs_path = Path(workdir) / rel
        if not abs_path.is_file():
            problems.append(f"{rel}: missing")
            continue
        if file_sha256(abs_path) != f.get("sha256"):
            problems.append(f"{rel}: content changed since plan")
            continue
        now_inbound = inbound_links(workdir, rel)
        if sorted(now_inbound) != sorted(f.get("inbound", [])):
            problems.append(f"{rel}: inbound links changed since plan")
            continue
        entry = live.get(rel)
        if entry is not None and isinstance(entry.get("days_since_doc"), (int, float)) \
                and entry["days_since_doc"] < plan.get("min_days", 0):
            problems.append(f"{rel}: no longer stale")
            continue
        valid.append(f)

    print(f"plan {plan['id']}: {len(valid)} valid, {len(problems)} skipped")
    for p in problems:
        print(f"  ! {p}")
    if not valid:
        print("nothing valid to execute")
        return 1
    commands = []
    for f in valid:
        if f.get("tracked"):
            commands.append((f["path"], ["git", "-C", workdir, "rm", "-q", "--", f["path"]]))
        else:
            commands.append((f["path"], ["rm", "--", str(Path(workdir) / f["path"])]))
    print("\ncommands:")
    for _, argv in commands:
        print("  " + " ".join(argv))
    if args.dry_run:
        log_transcript({"kind": "clean-dry-run", "plan": plan["id"],
                        "files": [f["path"] for f in valid]})
        print("\ndry run: nothing executed")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("refusing to execute without a TTY confirm; pass --yes", file=sys.stderr)
            return 1
        answer = input(f"\nExecute {len(valid)} deletion(s)? [y/N] ").strip().lower()
        if answer != "y":
            print("aborted — plan unchanged")
            return 1

    results = {}
    for rel, argv in commands:
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
            results[rel] = "deleted" if proc.returncode == 0 else f"failed: {proc.stderr.strip()[:200]}"
        except Exception as exc:
            results[rel] = f"failed: {exc}"
        print(f"  {results[rel]}: {rel}")
    plan["status"] = "executed" if all(v == "deleted" for v in results.values()) else "executed-partial"
    plan["executed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    plan["results"] = results
    plan_path.write_text(json.dumps(plan, indent=2) + "\n")
    log_transcript({"kind": "clean-execute", "plan": plan["id"], "results": results})
    if load_config().get("mode") == "act":
        set_persistent_mode("plan")
        print("mode reverted to plan after execution")
    print("\nnext steps: review `git status`, commit deletions (+CHANGELOG), deploy "
          "(localweave-update.zsh), then RAG syncs automatically on next search "
          "(or force rag_sync).")
    return 0 if plan["status"] == "executed" else 1


def cmd_ask(args) -> int:
    t0 = time.time()
    query = " ".join(args.query)
    notes: list[str] = []
    memory_items, rag_hits, docs = [], [], []
    transcripts = ""

    if not args.no_memory:
        try:
            memory_items = memory_search(query, args.memory_limit, not args.scoped, args.client)
            log(f"memory: {len(memory_items)} result(s)")
        except Exception as exc:
            notes.append(f"memory search failed: {exc}")
    if not args.no_rag:
        try:
            rag_hits = rag_search(query, args.rag_top_k)
            log(f"rag: {len(rag_hits)} hit(s)")
        except Exception as exc:
            notes.append(f"RAG search failed: {exc}")
    if not args.no_deja:
        try:
            transcripts = deja_search(query)
            log(f"transcripts: {len(transcripts)} chars recalled")
        except Exception as exc:
            notes.append(f"transcript search failed: {exc}")
    try:
        all_docs = doc_inventory(args.workdir, max_docs=300)
        docs = relevant_docs(all_docs, query, limit=5)
        doc_summaries(args.workdir, docs)
        log(f"docs: {len(docs)} relevant of {len(all_docs)} inventoried")
    except Exception as exc:
        notes.append(f"doc inventory failed: {exc}")

    evidence = evidence_block(memory_items, rag_hits, docs, notes, transcripts)
    user_prompt = f"Question: {query}\n\n{evidence}\n\nAnswer using only the evidence above, with citations."
    log(f"synthesizing with {ORNITH_MODEL} (loaded={ornith_loaded()})")
    try:
        answer, cut_off = synthesize(user_prompt, args.max_tokens)
    except Exception as exc:
        print(f"synthesis failed: {exc}", file=sys.stderr)
        print(f"evidence gathered (memory={len(memory_items)}, rag={len(rag_hits)}, "
              f"transcripts={len(transcripts)} chars, docs={len(docs)}); retry the ask",
              file=sys.stderr)
        return 1
    if answer and cut_off:
        log("WARNING: the answer is cut off; try a higher --max-tokens")
    if not answer:
        answer = "(Ornith returned an empty response; evidence was gathered — retry or check router logs.)"
    log_transcript({
        "kind": "ask", "question": query[:300], "answer_chars": len(answer),
        "cut_off": cut_off,
        "evidence": {"memory": len(memory_items), "rag": len(rag_hits),
                     "docs": len(docs), "transcripts_chars": len(transcripts),
                     "unavailable": notes},
        "elapsed_s": round(time.time() - t0, 2),
    }, enabled=not args.no_transcript)

    if args.json:
        print(json.dumps({
            "question": query,
            "answer": answer,
            "cut_off": cut_off,
            "evidence": {"memory": memory_items, "rag": rag_hits, "docs": docs,
                         "transcripts": transcripts, "unavailable": notes},
        }, indent=2))
    else:
        print(answer)
        print("\n--- evidence ---")
        print(f"memory: {len(memory_items)} result(s) | rag: {len(rag_hits)} hit(s) "
              f"| transcripts: {len(transcripts)} chars | docs: {len(docs)} shown "
              f"| unavailable: {len(notes)}")
        for n in notes:
            print(f"  ! {n}")
    return 0


def cmd_draft(args) -> int:
    instruction = " ".join(args.instruction)
    log(f"drafting proposal for {args.path} (read-only; never applied)")
    result = cli_coder_stdio_call("draft_doc_update", {
        "path": args.path, "instruction": instruction, "workdir": args.workdir,
    }, timeout=DRAFT_TIMEOUT)
    _text = result if isinstance(result, str) else json.dumps(result)
    log_transcript({"kind": "draft", "path": args.path,
                    "instruction": instruction[:200], "proposal_chars": len(_text)})
    if args.full:
        print(json.dumps(result, indent=2) if not isinstance(result, str) else result)
    else:
        text = result if isinstance(result, str) else json.dumps(result, indent=2)
        print(text[:4000])
        if len(text) > 4000:
            print(f"\n... truncated ({len(text)} chars total; re-run with --full)")
    if isinstance(result, dict) and result.get("complete") is False:
        print(f"\nWARNING: {result.get('note')}", file=sys.stderr)
    print("\nREAD-ONLY proposal — not applied. Review the diff, then apply manually "
          "if accepted (update guides in place; never via this tool).")
    return 0


def cmd_probe(args) -> int:
    """One tool-shaped request reporting the live transport (native vs
    raw-text XML) and reasoning separation for the configured model."""
    tool = {"type": "function", "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {"type": "object", "properties": {
            "city": {"type": "string", "description": "City name."},
            "days": {"type": "integer", "description": "Forecast horizon in days."},
        }, "required": ["city"]},
    }}
    payload = {"model": ORNITH_MODEL,
               "messages": [{"role": "user", "content": "What is the weather in Ahmedabad over the next 3 days?"}],
               "tools": [tool], "temperature": 0.0, "max_tokens": 1024}
    try:
        out = http_json("POST", f"{ROUTER_URL}/v1/chat/completions", payload, timeout=240)
    except Exception as exc:
        print(json.dumps({"model": ORNITH_MODEL, "transport": "error", "error": str(exc)}, indent=2))
        return 1
    choice = out["choices"][0]
    msg = choice["message"]
    content = msg.get("content") or ""
    if msg.get("tool_calls"):
        transport = "native"
        call = msg["tool_calls"][0].get("function", {})
    elif "<tool_call>" in content:
        transport = "raw-text"
        call = content.strip()[:300]
    else:
        transport = "none"
        call = content.strip()[:300]
    print(json.dumps({
        "model": ORNITH_MODEL,
        "transport": transport,
        "finish_reason": choice.get("finish_reason"),
        "reasoning_content_chars": len(msg.get("reasoning_content") or ""),
        "tool_call": call,
    }, indent=2))
    return 0 if transport in ("native", "raw-text") else 1


def cmd_status(args) -> int:
    report = {}
    try:
        report["memory_search"] = "ok" if isinstance(
            memory_search("test", 1, True, None), list) else "unexpected"
    except Exception as exc:
        report["memory_search"] = f"FAILED: {exc}"
    try:
        report["rag_server"] = server_status("qwenstack-rag")
        st = rag_status()
        report["rag"] = st if st else "not running (orchestrator will start on ask)"
    except Exception as exc:
        report["rag"] = f"FAILED: {exc}"
    try:
        docs = doc_inventory(DEFAULT_WORKDIR, max_docs=1)
        report["cli_coder_docs"] = f"ok ({len(docs)}+ docs)"
    except Exception as exc:
        report["cli_coder_docs"] = f"FAILED: {exc}"
    report["ornith_loaded"] = ornith_loaded()
    report["localweave_url"] = LOCALWEAVE_URL
    report["router_url"] = ROUTER_URL
    print(json.dumps(report, indent=2, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="ornith-harness", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_ask = sub.add_parser("ask", help="grounded Q&A over memory + RAG + docs")
    p_ask.add_argument("query", nargs="+")
    p_ask.add_argument("--workdir", default=DEFAULT_WORKDIR)
    p_ask.add_argument("--memory-limit", type=int, default=5)
    p_ask.add_argument("--rag-top-k", type=int, default=5)
    p_ask.add_argument("--no-memory", action="store_true")
    p_ask.add_argument("--no-rag", action="store_true")
    p_ask.add_argument("--no-deja", action="store_true", help="skip transcript recall")
    p_ask.add_argument("--client", default=None, help="X-Client-ID scope (with --scoped)")
    p_ask.add_argument("--scoped", action="store_true",
                       help="scope memory search to one client (default: cross-client)")
    p_ask.add_argument("--max-tokens", type=int, default=ASK_MAX_TOKENS,
                       help="limit for reasoning plus answer (default: %(default)s)")
    p_ask.add_argument("--json", action="store_true")
    p_ask.add_argument("--no-transcript", action="store_true",
                       help="skip JSONL transcript logging")
    p_ask.set_defaults(func=cmd_ask)

    p_draft = sub.add_parser("draft", help="read-only doc update proposal via cli-coder")
    p_draft.add_argument("path")
    p_draft.add_argument("instruction", nargs="+")
    p_draft.add_argument("--workdir", default=DEFAULT_WORKDIR)
    p_draft.add_argument("--full", action="store_true")
    p_draft.set_defaults(func=cmd_draft)

    p_clean = sub.add_parser("clean", help="stale-doc cleanup: plan (default) or --execute a plan in act mode")
    p_clean.add_argument("--workdir", default=DEFAULT_WORKDIR)
    p_clean.add_argument("--min-days", type=int, default=99)
    p_clean.add_argument("--include-archives", action="store_true",
                         help="include docs/architecture, docs/superpowers")
    p_clean.add_argument("--select", default="", help="comma/range selection (e.g. 1,3,5-8), skips prompt")
    p_clean.add_argument("--execute", default="", metavar="PLAN_ID")
    p_clean.add_argument("--mode", choices=["plan", "act"], default=None)
    p_clean.add_argument("--dry-run", action="store_true")
    p_clean.add_argument("--yes", action="store_true", help="skip execution confirmation")
    p_clean.set_defaults(func=cmd_clean)

    p_mode = sub.add_parser("mode", help="show or set persistent harness mode (plan|act)")
    p_mode.add_argument("value", nargs="?", choices=["plan", "act"])
    p_mode.set_defaults(func=cmd_mode)

    p_serena = sub.add_parser("serena", help="serena version/adapter/projects status (read-only)")
    p_serena.add_argument("projects", nargs="*", help="project names/paths (default: fleet config)")
    p_serena.add_argument("--health", action="store_true", help="run serena project health-check per project")
    p_serena.add_argument("--json", action="store_true")
    p_serena.set_defaults(func=cmd_serena)

    p_probe = sub.add_parser("probe", help="tool-call transport + reasoning check")
    p_probe.set_defaults(func=cmd_probe)

    p_status = sub.add_parser("status", help="backend health report")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
