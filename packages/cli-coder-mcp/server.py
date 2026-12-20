#!/usr/bin/env python3
"""CLI Coder Shell MCP server (read-only MVP).

Typed, guarded access to local repo tooling (git, rtk grep, ast-grep,
difft, scc) for frontier-model delegation. The local Ornith/daemon models
only summarize output and draft commit messages inside the server; all
execution is argv constructed in code from validated parameters — no shell
strings, no free-form command generation. Mutating operations are out of
scope for this MVP (see README trust model).

Env:
  LLAMA_ROUTER_URL     Router base (default http://127.0.0.1:9180)
  LLAMA_DAEMON_MODEL   Summarizer preset alias (default daemon)
  LLAMA_ORNITH_MODEL   Drafting preset alias (default ornith)
  CLI_CODER_TIMEOUT    Per-command timeout seconds (default 30); also the
                       floor for model calls, which scale with prompt size
  CLI_CODER_DRAFT_TIMEOUT  Ceiling for one model call, seconds (default 1500)
  CLI_CODER_MAX_OUTPUT Max chars returned per tool (default 12000)
  CLI_CODER_AUDIT_LOG  Audit jsonl path
                       (default ~/.llama-router/logs/cli-coder-audit.jsonl)
"""

import asyncio
import json
import logging
import math
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastmcp import FastMCP

logger = logging.getLogger("cli-coder-mcp")

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
BRANCH_RE = re.compile(r"^## (\S+)(?:\.\.\.(\S+))?(?: \[(.*)\])?$")
AHEAD_RE = re.compile(r"ahead (\d+)")
BEHIND_RE = re.compile(r"behind (\d+)")


@dataclass(frozen=True)
class Settings:
    router_url: str = "http://127.0.0.1:9180"
    daemon_model: str = "daemon"
    ornith_model: str = "ornith"
    timeout_seconds: float = 30.0
    max_model_timeout_seconds: float = 1500.0
    max_output_chars: int = 12000
    audit_log: Path = Path.home() / ".llama-router" / "logs" / "cli-coder-audit.jsonl"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            router_url=os.environ.get(
                "LLAMA_ROUTER_URL", "http://127.0.0.1:9180"
            ).rstrip("/"),
            daemon_model=os.environ.get("LLAMA_DAEMON_MODEL", "daemon"),
            ornith_model=os.environ.get("LLAMA_ORNITH_MODEL", "ornith"),
            timeout_seconds=float(os.environ.get("CLI_CODER_TIMEOUT", "30")),
            max_model_timeout_seconds=float(
                os.environ.get("CLI_CODER_DRAFT_TIMEOUT", "1500")
            ),
            max_output_chars=int(os.environ.get("CLI_CODER_MAX_OUTPUT", "12000")),
            audit_log=Path(
                os.environ.get(
                    "CLI_CODER_AUDIT_LOG",
                    str(
                        Path.home() / ".llama-router" / "logs" / "cli-coder-audit.jsonl"
                    ),
                )
            ).expanduser(),
        )


settings = Settings.from_env()
mcp = FastMCP("cli-coder")

_BINARIES: dict[str, str | None] = {
    "git": shutil.which("git") or "/usr/bin/git",
    "rtk": shutil.which("rtk"),
    "sg": shutil.which("sg") or shutil.which("ast-grep"),
    "difft": shutil.which("difft"),
    "scc": shutil.which("scc"),
}
_INSTALL_HINTS = {
    "rtk": "brew install rtk-ai/tap/rtk or see https://github.com/rtk-ai/rtk",
    "sg": "brew install ast-grep",
    "difft": "brew install difftastic",
    "scc": "brew install scc",
}


def _bin(name: str) -> str:
    path = _BINARIES.get(name)
    if not path:
        raise RuntimeError(
            f"required binary not found on PATH: {name} "
            f"({_INSTALL_HINTS.get(name, 'see README')})"
        )
    return path


def _resolve_root(workdir: str) -> Path:
    root = Path(workdir).expanduser().resolve()
    if not root.is_dir():
        raise RuntimeError(f"workdir is not a directory: {workdir}")
    return root


def _resolve_inside(root: Path, path: str) -> Path:
    raw = Path(path).expanduser()
    resolved = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
    if resolved != root and root not in resolved.parents:
        raise RuntimeError(f"path escapes workdir: {path}")
    return resolved


def _validate_token(value: str, name: str) -> str:
    if not value or value.startswith("-"):
        raise RuntimeError(f"invalid {name}: {value!r}")
    if any(ord(c) < 32 for c in value):
        raise RuntimeError(f"invalid {name}: control characters not allowed")
    return value


def _truncate(text: str, limit: int | None = None) -> tuple[str, bool]:
    limit = limit or settings.max_output_chars
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n[truncated]", True


MAX_FILE_CHARS = 200_000
DRAFT_INPUT_CHARS = 60_000
_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    ".ruff_cache",
    ".mypy_cache",
    ".tokensave",
    ".serena",
    ".history",
}


def _cap_input(text: str, cap: int) -> tuple[str, bool]:
    """Cap long input head+tail so summaries still see the doc's ending."""
    if len(text) <= cap:
        return text, False
    head = int(cap * 0.7)
    tail = cap - head
    return text[:head] + "\n\n[...middle truncated...]\n\n" + text[-tail:], True


# --- context/output budgeting --------------------------------------------
# Input caps and output budgets are derived from the model's live n_ctx
# (router /models) so raising `c` in presets.ini widens them automatically.
# Token estimates are deliberately conservative: overestimating input tokens
# only shrinks the input cap; the router has no-context-shift, so an
# underestimate would fail the request instead of silently dropping text.
CHARS_PER_TOKEN = 3.0  # markdown/code ~3.5-4; prose ~4
PROMPT_OVERHEAD_TOKENS = 512  # system prompt + chat template + instruction
REASONING_ALLOWANCE = 4096  # Ornith thinks first; thinking counts in max_tokens
DRAFT_OUTPUT_RATIO = 1.3  # a rewrite can run longer than the original
PREFILL_TPS = 300.0  # conservative (measured ~480 tok/s, M3 Max, Ornith Q5)
DECODE_TPS = 25.0  # conservative (measured ~39 tok/s)
_CTX_FALLBACK = 8192
_CTX_TTL_SECONDS = 60.0
_ctx_cache: dict[str, tuple[float, int]] = {}


def _est_tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def _ctx_from_entry(entry: dict[str, Any]) -> int | None:
    """n_ctx of a /models entry: live meta when loaded, else preset args."""
    meta = entry.get("meta") or {}
    if isinstance(meta.get("n_ctx"), int) and meta["n_ctx"] > 0:
        return int(meta["n_ctx"])
    status = entry.get("status") or {}
    args = status.get("args") if isinstance(status, dict) else None
    if isinstance(args, list):
        for flag in ("--ctx-size", "-c"):
            if flag in args:
                idx = args.index(flag)
                if idx + 1 < len(args) and str(args[idx + 1]).isdigit():
                    return int(args[idx + 1])
    return None


async def _model_ctx(model: str) -> int:
    """Context window for a router alias/id (cached briefly; safe fallback)."""
    now = time.monotonic()
    hit = _ctx_cache.get(model)
    if hit and now - hit[0] < _CTX_TTL_SECONDS:
        return hit[1]
    ctx = _CTX_FALLBACK
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
            resp = await client.get(f"{settings.router_url}/models")
            resp.raise_for_status()
            for entry in resp.json().get("data", []):
                if model == entry.get("id") or model in (entry.get("aliases") or []):
                    ctx = _ctx_from_entry(entry) or _CTX_FALLBACK
                    break
    except (httpx.HTTPError, ValueError):
        pass  # router down: _chat reports that clearly; keep the safe fallback
    _ctx_cache[model] = (now, ctx)
    return ctx


def _input_char_cap(n_ctx: int, max_tokens: int, hard_cap: int) -> int:
    """Largest input (chars) that fits n_ctx alongside the output budget."""
    room = n_ctx - max_tokens - PROMPT_OVERHEAD_TOKENS
    return max(1000, min(hard_cap, int(room * CHARS_PER_TOKEN)))


def _reasoning_budget(model: str, base: int) -> int:
    """Output budget plus thinking headroom for the reasoning (Ornith) model."""
    return base + (REASONING_ALLOWANCE if model == settings.ornith_model else 0)


def _model_timeout(prompt_chars: int, max_tokens: int) -> float:
    """Timeout that scales with prefill + worst-case decode, within bounds."""
    est = 30.0 + _est_tokens(prompt_chars) / PREFILL_TPS + max_tokens / DECODE_TPS
    return min(settings.max_model_timeout_seconds, max(settings.timeout_seconds, est))


def _draft_budget(doc_chars: int, n_ctx: int) -> tuple[int, int]:
    """(max input chars, max_tokens) for a whole-document rewrite.

    The output must hold the full rewritten doc plus thinking, so input and
    output share n_ctx: in + in*ratio + reasoning + overhead <= n_ctx.
    """
    usable = n_ctx - REASONING_ALLOWANCE - PROMPT_OVERHEAD_TOKENS
    max_in_tokens = max(0, int(usable / (1 + DRAFT_OUTPUT_RATIO)))
    max_in_chars = min(DRAFT_INPUT_CHARS, int(max_in_tokens * CHARS_PER_TOKEN))
    in_tokens = _est_tokens(min(doc_chars, max_in_chars))
    want = int(in_tokens * DRAFT_OUTPUT_RATIO) + REASONING_ALLOWANCE
    room = n_ctx - in_tokens - PROMPT_OVERHEAD_TOKENS
    return max_in_chars, max(1024, min(want, room))


def _read_file(root: Path, path: str, cap: int) -> tuple[Path, str, bool, int]:
    target = _resolve_inside(root, path)
    if not target.is_file():
        raise RuntimeError(f"not a file: {path}")
    text = target.read_text(encoding="utf-8", errors="replace")
    capped, truncated = _cap_input(text, cap)
    return target, capped, truncated, len(text)


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"```(?:json)?|```", "", text).strip()
    obj, _ = json.JSONDecoder().raw_decode(cleaned)
    if not isinstance(obj, dict):
        raise TypeError("model reply is not a JSON object")
    return obj


def _audit(
    tool: str, args_summary: str, exit_code: int | None, started: float, out_chars: int
) -> None:
    record = {
        "ts": datetime.now(UTC).isoformat(),
        "tool": tool,
        "args": args_summary[:200],
        "exit_code": exit_code,
        "duration_ms": round((time.monotonic() - started) * 1000),
        "output_chars": out_chars,
    }
    try:
        settings.audit_log.parent.mkdir(parents=True, exist_ok=True)
        with settings.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:  # best-effort; audit must never break the tool
        logger.debug("audit write failed: %s", exc)


async def _run(
    argv: list[str], cwd: Path, extra_env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL") if k in os.environ
    }
    if extra_env:
        env.update(extra_env)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(), timeout=settings.timeout_seconds
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(
            f"command timed out after {settings.timeout_seconds}s: {argv[0]}"
        ) from None
    return (
        proc.returncode or 0,
        out.decode(errors="replace"),
        err.decode(errors="replace"),
    )


async def _chat(
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    temperature: float = 0.2,
    timeout_seconds: float | None = None,
) -> str:
    """One chat completion against the router; returns message content."""
    content, _finish = await _chat_full(
        model, system, user, max_tokens, temperature, timeout_seconds
    )
    return content


async def _chat_full(
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    temperature: float = 0.2,
    timeout_seconds: float | None = None,
) -> tuple[str, str]:
    """Chat completion returning (content, finish_reason).

    finish_reason "length" means the output budget ran out (possibly during
    thinking) and the content is incomplete. Timeout defaults to an estimate
    from prompt size and max_tokens rather than the flat command timeout.
    """
    if timeout_seconds is None:
        timeout_seconds = _model_timeout(len(system) + len(user), max_tokens)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=5.0)
        ) as client:
            resp = await client.post(
                f"{settings.router_url}/v1/chat/completions", json=payload
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"llama.cpp router unreachable at {settings.router_url} "
            f"(is com.localweave.llama-router running?): {exc}"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"router returned HTTP {exc.response.status_code} for model {model}"
        ) from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(
            f"model {model} did not finish within {timeout_seconds:.0f}s "
            f"(raise CLI_CODER_DRAFT_TIMEOUT for very long inputs)"
        ) from exc
    choice = data["choices"][0]
    content = (choice["message"].get("content") or "").strip()
    return content, str(choice.get("finish_reason") or "")


def _rel(root: Path, target: Path) -> str:
    try:
        return target.relative_to(root).as_posix() or "."
    except ValueError:
        return str(target)


@mcp.tool()
async def git_status(workdir: str = ".") -> dict[str, Any]:
    """Repository status: branch, ahead/behind, and changed entries (capped)."""
    started = time.monotonic()
    root = _resolve_root(workdir)
    code, out, err = await _run(
        [_bin("git"), "-C", str(root), "status", "--porcelain=v1", "-b"], root
    )
    if code != 0:
        raise RuntimeError(f"git status failed: {err.strip()[:300]}")
    lines = out.splitlines()
    branch, upstream, ahead, behind = None, None, 0, 0
    entries = []
    for line in lines:
        if line.startswith("## "):
            m = BRANCH_RE.match(line)
            if m:
                branch, upstream = m.group(1), m.group(2)
                tail = m.group(3) or ""
                ahead = (
                    int(AHEAD_RE.search(tail).group(1)) if AHEAD_RE.search(tail) else 0
                )
                behind = (
                    int(BEHIND_RE.search(tail).group(1))
                    if BEHIND_RE.search(tail)
                    else 0
                )
            continue
        if line.strip():
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[-1]
            entries.append({"status": line[:2], "path": path})
    truncated = len(entries) > 200
    result = {
        "workdir": str(root),
        "branch": branch,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "clean": not entries,
        "entries": entries[:200],
        "truncated": truncated,
    }
    _audit("git_status", workdir, code, started, len(out))
    return result


@mcp.tool()
async def git_log(workdir: str = ".", n: int = 10, path: str = "") -> dict[str, Any]:
    """Recent commit history as hash/subject pairs."""
    started = time.monotonic()
    root = _resolve_root(workdir)
    n = max(1, min(50, n))
    argv = [
        _bin("git"),
        "-C",
        str(root),
        "log",
        "--format=%H%x1f%h%x1f%s%x1e",
        "-n",
        str(n),
    ]
    if path:
        argv += ["--", _rel(root, _resolve_inside(root, path))]
    code, out, err = await _run(argv, root)
    if code != 0:
        raise RuntimeError(f"git log failed: {err.strip()[:300]}")
    commits = []
    for rec in out.split("\x1e"):
        parts = rec.strip().split("\x1f")
        if len(parts) == 3 and parts[0]:
            commits.append({"hash": parts[1], "subject": parts[2]})
    _audit("git_log", f"n={n} path={path}", code, started, len(out))
    return {"workdir": str(root), "commits": commits}


@mcp.tool()
async def grep_text(
    pattern: str,
    workdir: str = ".",
    path: str = ".",
    max_results: int = 100,
) -> dict[str, Any]:
    """Search text with rtk grep; returns matched lines (capped).

    `pattern` is a grep regex passed as a single argv (never through a
    shell). Exit 1 from grep (no matches) is a normal empty result.
    """
    started = time.monotonic()
    _validate_token(pattern, "pattern")
    root = _resolve_root(workdir)
    target = _resolve_inside(root, path)
    if not target.exists():
        raise RuntimeError(f"path does not exist: {path}")
    max_results = max(1, min(500, max_results))
    argv = [_bin("rtk"), "grep", "-rn", "-e", pattern, str(target)]
    code, out, err = await _run(argv, root)
    if code not in (0, 1) or (code == 1 and out.strip()):
        raise RuntimeError(f"rtk grep failed (exit {code}): {err.strip()[:300]}")
    lines = [ln for ln in out.splitlines() if ln.strip()]
    result = {
        "pattern": pattern,
        "path": _rel(root, target),
        "matches": lines[:max_results],
        "truncated": len(lines) > max_results,
    }
    _audit("grep_text", f"pattern={pattern[:60]} path={path}", code, started, len(out))
    return result


@mcp.tool()
async def ast_search(
    pattern: str,
    workdir: str = ".",
    lang: str = "",
    path: str = ".",
    max_results: int = 50,
) -> dict[str, Any]:
    """Structural search with ast-grep (sg): AST pattern match, not text grep.

    `pattern` is an ast-grep pattern (e.g. ``print($X)``); `lang` (e.g.
    ``python``) is recommended when the target mixes languages.
    """
    started = time.monotonic()
    _validate_token(pattern, "pattern")
    if lang and not re.fullmatch(r"[A-Za-z0-9_+-]+", lang):
        raise RuntimeError(f"invalid lang: {lang!r}")
    root = _resolve_root(workdir)
    target = _resolve_inside(root, path)
    if not target.exists():
        raise RuntimeError(f"path does not exist: {path}")
    sg = _bin("sg")
    base = [sg, "run", "-p", pattern] + (["-l", lang] if lang else [])
    code, out, err = await _run(base + ["--json=compact", str(target)], root)
    matches: list[dict[str, Any]] = []
    if code == 0 and out.strip().startswith("["):
        try:
            for m in json.loads(out):
                rng = (m.get("range") or {}).get("start") or {}
                matches.append(
                    {
                        "file": m.get("file") or m.get("filename") or "",
                        "line": rng.get("line"),
                        "text": (m.get("text") or "").strip()[:200],
                    }
                )
        except (ValueError, AttributeError):
            matches = []
    if not matches:  # text-mode fallback (older ast-grep without --json)
        code2, out2, err2 = await _run(base + [str(target)], root)
        if code2 not in (0, 1):
            raise RuntimeError(
                f"ast-grep failed (exit {code2}): {(err2 or err).strip()[:300]}"
            )
        for ln in out2.splitlines():
            m = re.match(r"^(.*?):(\d+):(\d+):\s?(.*)$", ln)
            if m:
                matches.append(
                    {
                        "file": m.group(1),
                        "line": int(m.group(2)),
                        "text": m.group(4)[:200],
                    }
                )
    max_results = max(1, min(200, max_results))
    result = {
        "pattern": pattern,
        "lang": lang,
        "matches": matches[:max_results],
        "truncated": len(matches) > max_results,
    }
    _audit("ast_search", f"pattern={pattern[:60]} lang={lang}", code, started, len(out))
    return result


@mcp.tool()
async def diff_review(
    workdir: str = ".", rev: str = "HEAD", staged: bool = False
) -> dict[str, Any]:
    """Review the working-tree (or staged) diff, formatted with difftastic.

    Returns the changed file list plus the formatted diff (capped).
    ``rev`` is compared against the worktree/index (default HEAD).
    """
    started = time.monotonic()
    root = _resolve_root(workdir)
    if rev != "HEAD" and not re.fullmatch(r"[A-Za-z0-9._/-]+", rev):
        raise RuntimeError(f"invalid rev: {rev!r}")
    git = _bin("git")
    diff_args = (
        ["diff"] + (["--cached"] if staged else []) + ([] if rev == "HEAD" else [rev])
    )
    code, names_out, err = await _run(
        [git, "-C", str(root)] + diff_args + ["--name-only"], root
    )
    if code != 0:
        raise RuntimeError(f"git diff --name-only failed: {err.strip()[:300]}")
    files = [ln for ln in names_out.splitlines() if ln.strip()]
    difft = _BINARIES.get("difft")
    extra_env = {"GIT_EXTERNAL_DIFF": difft} if difft else None
    code, out, err = await _run([git, "-C", str(root)] + diff_args, root, extra_env)
    if code != 0:
        raise RuntimeError(f"git diff failed: {err.strip()[:300]}")
    text, truncated = _truncate(ANSI_RE.sub("", out))
    result = {
        "files": files,
        "diff": text,
        "truncated": truncated,
        "difft_used": bool(difft),
        "staged": staged,
        "rev": rev,
    }
    _audit("diff_review", f"rev={rev} staged={staged}", code, started, len(out))
    return result


@mcp.tool()
async def code_count(
    workdir: str = ".", path: str = ".", by_file: bool = False
) -> dict[str, Any]:
    """Line/language counts via scc, summarized (totals + top languages)."""
    started = time.monotonic()
    root = _resolve_root(workdir)
    target = _resolve_inside(root, path)
    if not target.exists():
        raise RuntimeError(f"path does not exist: {path}")
    argv = [_bin("scc"), "--format", "json"]
    if by_file:
        argv.append("--by-file")
    argv.append(str(target))
    code, out, err = await _run(argv, root)
    if code != 0:
        raise RuntimeError(f"scc failed: {err.strip()[:300]}")
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise RuntimeError(f"scc returned non-JSON output: {exc}") from exc
    entries = data if isinstance(data, list) else [data]
    languages = []
    total_code = 0
    total_files = 0
    files_out: list[dict[str, Any]] = []
    for e in entries:
        if not isinstance(e, dict) or "Name" not in e:
            continue
        total_code += int(e.get("Code") or 0)
        total_files += int(e.get("Count") or 0)
        languages.append(
            {
                "name": e.get("Name"),
                "code": int(e.get("Code") or 0),
                "files": int(e.get("Count") or 0),
            }
        )
        for f in e.get("Files") or []:
            if isinstance(f, dict):
                files_out.append(
                    {
                        "file": f.get("Filename") or f.get("Path") or "",
                        "code": int(f.get("Code") or 0),
                        "lines": int(f.get("Lines") or 0),
                    }
                )
    languages.sort(key=lambda d: d["code"], reverse=True)
    files_out.sort(key=lambda d: d["code"], reverse=True)
    result: dict[str, Any] = {
        "path": _rel(root, target),
        "total_code": total_code,
        "total_files": total_files,
        "languages": languages[:10],
    }
    if by_file:
        result["files"] = files_out[:200]
        result["truncated"] = len(files_out) > 200
    _audit("code_count", f"path={path} by_file={by_file}", code, started, len(out))
    return result


@mcp.tool()
async def summarize_output(text: str, max_sentences: int = 3) -> dict[str, Any]:
    """Summarize bulky tool/command output locally (daemon model).

    The caller frontier model receives only the summary — pair with the
    read-only catalog tools to keep raw dumps out of its context.
    """
    started = time.monotonic()
    n = max(1, min(10, max_sentences))
    system = (
        f"You summarize text in at most {n} sentences. Reply with only the summary."
    )
    model = settings.daemon_model
    cap = _input_char_cap(await _model_ctx(model), 800, MAX_FILE_CHARS)
    capped, truncated = _cap_input(text, cap)
    summary, finish = await _chat_full(model, system, capped, max_tokens=800)
    _audit("summarize_output", f"chars={len(text)}", 0, started, len(summary))
    return {
        "summary": summary,
        "chars_in": len(text),
        "input_truncated": truncated,
        "output_truncated": finish == "length",
    }


@mcp.tool()
async def draft_commit_message(
    workdir: str = ".", staged: bool = True
) -> dict[str, Any]:
    """Draft a commit message for the (staged) diff using the Ornith preset.

    Read-only: gathers the diff, asks the local model to draft, changes
    nothing. Subject line follows the repo convention (imperative, ≤72
    chars) when the diff makes that possible.
    """
    started = time.monotonic()
    root = _resolve_root(workdir)
    git = _bin("git")
    diff_args = ["diff"] + (["--cached"] if staged else [])
    code, names_out, err = await _run(
        [git, "-C", str(root)] + diff_args + ["--name-only"], root
    )
    if code != 0:
        raise RuntimeError(f"git diff --name-only failed: {err.strip()[:300]}")
    files = [ln for ln in names_out.splitlines() if ln.strip()]
    if not files:
        raise RuntimeError(
            "no diff to draft from (stage changes first, or pass staged=false)"
        )
    code, stat_out, _ = await _run(
        [git, "-C", str(root)] + diff_args + ["--stat"], root
    )
    code, diff_out, _ = await _run([git, "-C", str(root)] + diff_args, root)
    diff_text, _ = _truncate(diff_out, 6000)
    system = (
        "You draft git commit messages. Reply with only the message: a "
        "subject line (imperative mood, at most 72 characters, optional "
        "area prefix like 'feat:'/'fix:'/'Docs:'), a blank line, then 1-3 "
        "short bullets describing the change for the user of the code."
    )
    user = f"Diffstat:\n{stat_out.strip()}\n\nDiff:\n{diff_text}"
    model = settings.ornith_model
    message = await _chat(
        model,
        system,
        user,
        max_tokens=_reasoning_budget(model, 400),
        temperature=0.3,
    )
    _audit(
        "draft_commit_message",
        f"staged={staged} files={len(files)}",
        0,
        started,
        len(message),
    )
    return {"message": message, "files_changed": files, "staged": staged}


@mcp.tool()
async def summarize_file(
    path: str,
    workdir: str = ".",
    max_sentences: int = 3,
    engine: str = "daemon",
) -> dict[str, Any]:
    """Summarize a file the server reads itself (no caller-context cost).

    `engine` is "daemon" (fast resident 1.2B) or "ornith" (9B, better on
    long/technical docs). Input is capped head+tail with `input_truncated`.
    """
    started = time.monotonic()
    if engine not in ("daemon", "ornith"):
        raise RuntimeError(f"invalid engine: {engine!r} (expected daemon|ornith)")
    root = _resolve_root(workdir)
    model = settings.daemon_model if engine == "daemon" else settings.ornith_model
    max_tokens = _reasoning_budget(model, 800)
    cap = _input_char_cap(await _model_ctx(model), max_tokens, MAX_FILE_CHARS)
    target, text, truncated, full_len = _read_file(root, path, cap)
    n = max(1, min(10, max_sentences))
    system = (
        f"You summarize text in at most {n} sentences. Reply with only the summary."
    )
    summary, finish = await _chat_full(model, system, text, max_tokens=max_tokens)
    _audit("summarize_file", f"path={path} engine={engine}", 0, started, len(summary))
    return {
        "path": _rel(root, target),
        "summary": summary,
        "chars_in": full_len,
        "input_truncated": truncated,
        "output_truncated": finish == "length",
        "engine": engine,
    }


@mcp.tool()
async def extract_fields_file(
    path: str, fields: list[str], workdir: str = "."
) -> dict[str, Any]:
    """Extract structured fields from a file the server reads itself.

    Returns {"_unparsed": raw} in `fields` if the model reply is not JSON.
    """
    started = time.monotonic()
    if not fields:
        raise RuntimeError("fields must not be empty")
    root = _resolve_root(workdir)
    model = settings.daemon_model
    cap = _input_char_cap(await _model_ctx(model), 800, MAX_FILE_CHARS)
    target, text, truncated, _full = _read_file(root, path, cap)
    system = (
        "You extract structured data. Reply with ONLY a JSON object with "
        f"exactly these keys: {', '.join(fields)}. Use null for missing "
        "values. No other text."
    )
    raw = await _chat(model, system, text, max_tokens=800)
    try:
        parsed: dict[str, Any] = _parse_json_object(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = {"_unparsed": raw}
    _audit("extract_fields_file", f"path={path}", 0, started, len(raw))
    return {
        "path": _rel(root, target),
        "fields": parsed,
        "input_truncated": truncated,
    }


@mcp.tool()
async def doc_inventory(
    workdir: str = ".", path: str = ".", max_docs: int = 100
) -> dict[str, Any]:
    """Inventory markdown docs with git freshness (stale-doc report).

    Deterministic (no LLM): per doc, size + last-commit date; a doc is
    stale when untouched for >30 days while code in the tree moved after it.
    """
    started = time.monotonic()
    root = _resolve_root(workdir)
    target = _resolve_inside(root, path)
    if not target.is_dir():
        raise RuntimeError(f"path is not a directory: {path}")
    max_docs = max(1, min(500, max_docs))
    git = _bin("git")

    def _parse_date(s: str | None) -> Any:
        if not s:
            return None
        try:
            return datetime.strptime(s, "%Y-%m-%d").date()
        except ValueError:
            return None

    latest_date = None
    latest_str = None
    code0, out0, _ = await _run(
        [git, "-C", str(root), "log", "-1", "--format=%cs"], root
    )
    if code0 == 0 and out0.strip():
        latest_str = out0.strip()
        latest_date = _parse_date(latest_str)
    today = datetime.now(UTC).date()
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fn in filenames:
            if fn.lower().endswith((".md", ".markdown")):
                found.append(Path(dirpath) / fn)
    found.sort(key=lambda f: f.relative_to(root).as_posix())
    docs: list[dict[str, Any]] = []
    for f in found[:max_docs]:
        rel = f.relative_to(root).as_posix()
        code2, out2, _ = await _run(
            [git, "-C", str(root), "log", "-1", "--format=%cs", "--", rel], root
        )
        date_str = out2.strip() if code2 == 0 and out2.strip() else None
        d = _parse_date(date_str)
        days = (today - d).days if d else None
        stale = bool(
            d and latest_date and d < latest_date and days is not None and days > 30
        )
        docs.append(
            {
                "path": rel,
                "size_bytes": f.stat().st_size,
                "last_commit_date": date_str,
                "days_since_doc": days,
                "untracked": d is None,
                "stale": stale,
            }
        )
    _audit("doc_inventory", f"path={path} docs={len(docs)}", 0, started, 0)
    return {
        "workdir": str(root),
        "path": _rel(root, target),
        "doc_count": len(docs),
        "total_found": len(found),
        "truncated": len(found) > len(docs),
        "latest_code_commit_date": latest_str,
        "docs": docs,
    }


@mcp.tool()
async def draft_doc_update(
    path: str, instruction: str, workdir: str = "."
) -> dict[str, Any]:
    """Draft a revised version of a document (proposal only, never applied).

    Ornith rewrites the whole document from the current text, recent
    commit subjects for the file, and your instruction. The caller decides
    whether/how to apply the returned proposal.
    """
    started = time.monotonic()
    if not instruction.strip():
        raise RuntimeError("instruction must not be empty")
    root = _resolve_root(workdir)
    target = _resolve_inside(root, path)
    if not target.is_file():
        raise RuntimeError(f"not a file: {path}")
    text = target.read_text(encoding="utf-8", errors="replace")
    full_len = len(text)
    model = settings.ornith_model
    max_in_chars, max_tokens = _draft_budget(full_len, await _model_ctx(model))
    if full_len > max_in_chars:
        # A head+tail cut would make Ornith "rewrite" a doc missing its middle.
        raise RuntimeError(
            f"{path} is {full_len} chars; whole-document drafts fit at most "
            f"{max_in_chars} with the current context window. Draft one "
            "section at a time, or raise `c` for ornith in presets.ini."
        )
    rel = _rel(root, target)
    evidence = ""
    try:
        _c, log_out, _e = await _run(
            [_bin("git"), "-C", str(root), "log", "-5", "--format=%s", "--", rel],
            root,
        )
        evidence = log_out.strip()
    except RuntimeError:
        evidence = ""
    system = (
        "You draft documentation updates. Reply with ONLY the full revised "
        "document in markdown. Preserve frontmatter and structure unless the "
        "instruction says otherwise. Use only the evidence provided; do not "
        "invent features, paths, or commands."
    )
    user = (
        f"Instruction: {instruction.strip()}\n\n"
        f"Recent commits touching this file:\n{evidence or '(none)'}\n\n"
        f"Current document:\n{text}"
    )
    proposal, finish = await _chat_full(
        model, system, user, max_tokens=max_tokens, temperature=0.3
    )
    complete = finish != "length" and bool(proposal)
    _audit(
        "draft_doc_update", f"path={path}", 0 if complete else 1, started, len(proposal)
    )
    if complete:
        note = "draft only — not applied"
    elif not proposal:
        note = (
            "INCOMPLETE: output budget ran out during thinking; no "
            "proposal produced — retry or draft a smaller section"
        )
    else:
        note = (
            "INCOMPLETE: proposal was cut off at the output budget — do "
            "not apply; draft a smaller section instead"
        )
    return {
        "path": rel,
        "proposal": proposal,
        "complete": complete,
        "finish_reason": finish,
        "max_tokens": max_tokens,
        "based_on_chars": full_len,
        "input_truncated": False,
        "note": note,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=__import__("sys").stderr)
    mcp.run(transport="stdio")
