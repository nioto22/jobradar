"""No secret may reach the console, the logs, the database or Telegram reports (fake values only)."""
import logging
import sys
from functools import partial

import httpx
import pytest

import jobradar.config as config_mod
import jobradar.graph as graph_mod
from conftest import ROOT, mock_http
from jobradar.__main__ import main
from jobradar.agents.collector import collect_one
from jobradar.agents.notifier import Telegram
from jobradar.connectors.apis import _ft_access_token, _ft_token
from jobradar.redact import redact

FAKE = {
    "TELEGRAM_BOT_TOKEN": "123456789:FAKE-telegram-token",
    "ADZUNA_APP_ID": "fakeadzunaid",
    "ADZUNA_APP_KEY": "fake+adzuna/key",      # percent-encoded by httpx in the URL
    "SERPAPI_KEY": "fakeserpapikey",
}
LEAKS = [*FAKE.values(), "fake%2Badzuna%2Fkey"]


def assert_clean(text: str) -> None:
    assert [s for s in LEAKS if s in text] == []


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """Runs the real CLI with fake secrets, a mocked network and no access to the real .env."""
    for key in list(config_mod.os.environ):
        if key.startswith(("ANTHROPIC_", "FRANCE_TRAVAIL_", "IMAP_", "JOBRADAR_")):
            monkeypatch.delenv(key)
    for key, value in {**FAKE, "TELEGRAM_CHAT_ID": "1", "JOBRADAR_CONFIG_DIR": str(ROOT / "config"),
                       "JOBRADAR_DATA_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config_mod, "ROOT", tmp_path)
    root, level = logging.getLogger(), logging.getLogger().level
    # pytest already has root handlers: without force, main() would not install its own
    monkeypatch.setattr(logging, "basicConfig", partial(logging.basicConfig, force=True))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)

    def run(http, *argv):
        monkeypatch.setattr(graph_mod, "PoliteHttp", lambda **_: http)
        return main(list(argv))
    yield run
    root.handlers.clear()
    root.setLevel(level)


def test_doctor_hides_secrets(cli, capsys):
    assert cli(mock_http({"adzuna": (401, "no"), "telegram": (404, "no")}), "doctor") == 1
    out = capsys.readouterr().out
    assert "❌ Adzuna" in out and "❌ Telegram" in out and "401" in out and "404" in out
    assert_clean(out)


def test_retry_log_and_crash_traceback_hide_secrets(cli, capsys):
    def down(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    http = mock_http({})
    http.client = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(httpx.ConnectError) as err:
        cli(http, "test-telegram")
    sys.excepthook(err.type, err.value, err.tb)        # what the interpreter does on a crash
    logs = capsys.readouterr().err
    assert "(retry)" in logs and "Traceback" in logs
    assert_clean(logs)


@pytest.mark.parametrize("connector", ["adzuna", "serpapi_google_jobs"])
def test_failed_collect_hides_secrets(cli, capsys, make_ctx, settings, db, connector):
    cli(mock_http({}), "sources")                      # installs the real logging setup
    settings.adzuna_app_id, settings.adzuna_app_key = FAKE["ADZUNA_APP_ID"], FAKE["ADZUNA_APP_KEY"]
    settings.serpapi_key = FAKE["SERPAPI_KEY"]
    source = next(s for s in db.list_sources() if s.connector == connector)
    entry = collect_one({"source_id": source.id, "profile_id": settings.profiles[0].id},
                        make_ctx({"://": (401, "no")}))["collect_log"][0]
    assert entry["status"] == "error" and "401" in entry["error"]
    logs = capsys.readouterr().err
    assert "Traceback" in logs
    assert_clean(logs + entry["error"])
    assert_clean(str([dict(r) for r in db._all("SELECT last_error FROM sources")]))      # raw rows


def test_errors_stored_before_the_fix_are_hidden(cli, capsys, db):
    source_id = db.list_sources()[0].id
    db.record_source_result(source_id, ok=False, error=f"401 for url ?app_key={FAKE['ADZUNA_APP_KEY']}")
    cli(mock_http({}), "sources")                      # same database file as the `db` fixture
    out = capsys.readouterr().out
    assert "401 for url" in out
    assert_clean(out)


def test_redact_survives_non_utf8_env_and_masks_escaped_forms(monkeypatch):
    monkeypatch.setenv("OTHER_APP_PASSWORD", "caf\udce9-pass")      # Latin-1 byte as os.environ exposes it
    monkeypatch.setenv("IMAP_PASSWORD", r"fake\password")
    assert redact(f"LOGIN failed: {rb'fake\password'!r} caf\udce9-pass") == "LOGIN failed: b'***' ***"


def test_server_reply_is_masked_before_being_truncated(monkeypatch, make_ctx, settings, caplog):
    secret = "fake-france-travail-secret"
    monkeypatch.setenv("FRANCE_TRAVAIL_CLIENT_SECRET", secret)
    settings.france_travail_client_id, settings.france_travail_client_secret = "fake-id", secret
    monkeypatch.setitem(_ft_token, "value", None)                    # cached by other tests
    body = "x" * 290 + secret                                        # crosses the 300-character cut
    ctx = make_ctx({"://": (401, body)})
    with pytest.raises(RuntimeError) as err:
        _ft_access_token(ctx)
    assert "xfake" not in str(err.value)
    settings.dry_run, settings.telegram_token, settings.telegram_chat_id = False, "t", "1"
    Telegram(settings, ctx.http).send("hello")
    assert "Telegram 401" in caplog.text and "xfake" not in caplog.text
