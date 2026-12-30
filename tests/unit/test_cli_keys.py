"""Unit tests for the `localweave keys` command. All keys here are made up."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

import httpx
import pytest

from localweave.cli import ReloadStatus, main, reload_router
from localweave.config import Settings


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "api-keys.json"
    p.write_text(json.dumps({"keys": {"old-secret": {"client_name": "old-app"}}}))
    settings = Settings(
        config_dir=str(tmp_path), data_dir=str(tmp_path / "data"), port=9999
    )
    with patch("localweave.cli.get_settings", return_value=settings):
        yield p


@pytest.fixture
def router():
    with patch(
        "localweave.cli.reload_router", return_value=ReloadStatus.RELOADED
    ) as mock:
        yield mock


def test_no_arguments_starts_router():
    with patch("localweave.main.run") as run:
        assert main([]) == 0
    run.assert_called_once_with()


@pytest.mark.parametrize("argv", [["add", "my-app"], ["rotate", "old-app"]])
def test_only_the_key_goes_to_stdout(path, router, capsys, argv):
    assert main(["keys", *argv]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("lw_") and out.count("\n") == 1
    assert out.strip() not in err and str(path) in err


@pytest.mark.parametrize(
    "status", [ReloadStatus.OUTDATED, ReloadStatus.OTHER_FILE, ReloadStatus.FAILED]
)
@pytest.mark.parametrize(
    "argv", [["add", "my-app"], ["rotate", "old-app"], ["revoke", "old-app", "--yes"]]
)
def test_stops_before_saving_when_router_does_not_match(
    path, router, capsys, status, argv
):
    router.return_value = status
    before = path.read_bytes()
    assert main(["keys", *argv]) == 1
    assert path.read_bytes() == before and capsys.readouterr().out == ""


def test_offline_router_is_fine(path, router, capsys):
    router.return_value = ReloadStatus.OFFLINE
    assert main(["keys", "add", "my-app"]) == 0
    assert "next starts" in capsys.readouterr().err


def test_failed_reload_still_shows_new_key(path, router, capsys):
    router.side_effect = [ReloadStatus.RELOADED, ReloadStatus.FAILED]
    assert main(["keys", "rotate", "old-app"]) == 1
    out, err = capsys.readouterr()
    assert out.startswith("lw_") and "old key may still work" in err


@pytest.mark.parametrize("argv", [["add", "my-app"], ["rotate", "old-app"]])
def test_unshown_key_still_reloads_router(path, router, capsys, argv):
    with patch("localweave.cli.print", side_effect=_closed_stdout, create=True):
        assert main(["keys", *argv]) == 1
    assert router.call_count == 2
    err = capsys.readouterr().err
    assert f"localweave keys rotate {argv[1]}" in err and "lw_" not in err


def _closed_stdout(*args, file=None, **kwargs):
    if file is None:
        raise BrokenPipeError
    print(*args, file=file, **kwargs)


@pytest.mark.parametrize(
    "answer, code, kept", [("y", 0, False), ("", 1, True), (EOFError, 1, True)]
)
def test_revoke_asks_first(path, router, answer, code, kept):
    with patch("builtins.input", side_effect=[answer]):
        assert main(["keys", "revoke", "old-app"]) == code
    assert ("old-secret" in path.read_text()) is kept


def test_revoke_yes_skips_question(path, router):
    with patch("builtins.input", side_effect=AssertionError):
        assert main(["keys", "revoke", "old-app", "--yes"]) == 0


def test_refused_change_reports_error(path, router, capsys):
    assert main(["keys", "add", "old-app"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "already has a key" in err


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_list_never_shows_keys(path, router, capsys, extra):
    main(["keys", "add", "my-app", "--no-enhance"])
    key = capsys.readouterr().out.strip()
    router.reset_mock()
    assert main(["keys", "list", *extra]) == 0
    router.assert_not_called()
    out = capsys.readouterr().out
    assert "old-app" in out and "my-app" in out
    assert not any(s in out for s in ("old-secret", key, "sha256:"))
    if extra:
        rows = json.loads(out)
        assert set(rows[0]) == {
            "client_name",
            "enhance",
            "description",
            "created_at",
            "stored",
        }
        assert [r["enhance"] for r in rows] == [True, False]


@pytest.mark.parametrize(
    "reply, expected",
    [
        (lambda p: httpx.Response(200, json={"config_path": p}), "RELOADED"),
        (lambda p: httpx.Response(200, json={"config_path": "/else"}), "OTHER_FILE"),
        (lambda p: httpx.Response(200, json={"count": 1}), "OUTDATED"),
        (lambda p: httpx.Response(500, json={}), "FAILED"),
        (lambda p: httpx.Response(200, text="not json"), "FAILED"),
        (lambda p: httpx.Response(200, json=[]), "FAILED"),
        (lambda p: httpx.ReadTimeout("slow"), "FAILED"),
        (lambda p: httpx.ConnectError("off"), "OFFLINE"),
    ],
)
def test_reload_router(tmp_path, reply, expected):
    path = tmp_path / "api-keys.json"
    settings = Settings(host="0.0.0.0", port=9999, data_dir=str(tmp_path))
    with patch("localweave.cli.httpx.post", side_effect=[reply(str(path.resolve()))]) as post:
        assert reload_router(settings, path) is ReloadStatus[expected]
    assert post.call_args.args[0] == "http://127.0.0.1:9999/v1/api-keys/reload"


def test_reload_router_ignores_proxy_settings(tmp_path, monkeypatch):
    """A proxy must not make a running router look offline."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            body = json.dumps({"config_path": str(path.resolve())}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    path = tmp_path / "api-keys.json"
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        settings = Settings(port=server.server_port, data_dir=str(tmp_path))
        status = reload_router(settings, path)
        server.shutdown()
    assert status is ReloadStatus.RELOADED and seen == ["/v1/api-keys/reload"]
