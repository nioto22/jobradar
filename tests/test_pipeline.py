from conftest import FakeProvider, load_json, mock_http

from jobradar.agents import automation
from jobradar.agents.analyst import ingest, run_analyst
from jobradar.agents.collector import collect_one, plan_tasks
from jobradar.agents.notifier import Telegram, format_job, keyboard, run_notifier
from jobradar.models import RawJob


def test_plan_tasks_respects_intervals_and_agnostic(make_ctx, db):
    ctx = make_ctx()
    tasks = plan_tasks(ctx)
    pairs = {(t["source_id"], t["profile_id"]) for t in tasks}
    assert ("email_alerts", None) in pairs                  # connecteur sans profil : 1 seule tâche
    assert ("ws_linkedin_public", None) in pairs
    assert ("france_travail", "paris_hybride") in pairs
    assert ("france_travail", "geneve") not in pairs
    assert ("remoteok", "full_remote") in pairs
    db.mark_source_run("remoteok", "full_remote")
    assert ("remoteok", "full_remote") not in {(t["source_id"], t["profile_id"]) for t in plan_tasks(ctx)}
    assert ("remoteok", "full_remote") in {(t["source_id"], t["profile_id"]) for t in plan_tasks(ctx, force=True)}
    only = plan_tasks(ctx, only_profiles=["geneve"])
    assert all(t["profile_id"] in (None, "geneve") for t in only)


def test_collect_one_logs_skip_and_errors(make_ctx, db):
    ctx = make_ctx({"remoteok.com/api": (500, "boom")})
    skipped = collect_one({"source_id": "france_travail", "profile_id": "paris_hybride"}, ctx)
    assert skipped["collect_log"][0]["status"] == "skipped"
    err = collect_one({"source_id": "remoteok", "profile_id": "full_remote"}, ctx)
    assert err["collect_log"][0]["status"] == "error"
    health = {h["id"]: h for h in db.source_health()}
    assert health["remoteok"]["fail_count"] == 1 and health["france_travail"]["fail_count"] == 0


def test_collect_one_ok(make_ctx, db):
    ctx = make_ctx({"remoteok.com/api": (200, load_json("remoteok.json"))})
    out = collect_one({"source_id": "remoteok", "profile_id": "full_remote"}, ctx)
    assert out["collect_log"][0]["status"] == "ok" and len(out["raw_jobs"]) == 2
    assert not db.source_due("remoteok", "full_remote", 6)


def test_notifier_format_and_dry_run(settings, db, capsys):
    ingest([RawJob(source_id="remoteok", title="Android Engineer <KMP>", company="R&D", location="Europe",
                   url="https://remoteok.com/remote-jobs/901?a=1&b=2", description="remote kotlin multiplatform",
                   remote_hint="full_remote", via="Remote OK").model_dump(mode="json")], db)
    run_analyst(settings, db, FakeProvider(), "fake")
    tg = Telegram(settings, mock_http({}))
    stats = run_notifier(settings, db, tg)
    assert stats["sent"] == 1
    out = capsys.readouterr().out
    assert "Android Engineer &lt;KMP&gt;" in out          # échappement HTML
    assert "R&amp;D" in out and "a=1&amp;b=2" in out
    assert "Remote OK" in out                            # attribution
    # dry-run : rien n'est marqué comme envoyé
    assert len(db.pending_notifications(0, 10)) == 1
    # vrai envoi : marqué, puis plus de double notification
    settings.dry_run, settings.telegram_token, settings.telegram_chat_id = False, "t", "1"
    real = Telegram(settings, mock_http({"api.telegram.org": (200, {"ok": True, "result": {"message_id": 42}})}))
    real.pause_s = 0
    assert run_notifier(settings, db, real)["sent"] == 1
    assert run_notifier(settings, db, real)["sent"] == 0
    assert db.pending_notifications(0, 10) == []


def test_keyboard_callback_data_fits_telegram_limit():
    kb = keyboard("abcdef123456")
    for row in kb["inline_keyboard"]:
        for b in row:
            assert len(b["callback_data"].encode()) <= 64


def test_automation_housekeeping_and_scout_decision(settings, db):
    need, why = automation.scout_needed(settings, db)
    assert need and why == "premier lancement"
    from jobradar.db import iso
    db.set_kv("last_scout", iso())
    assert automation.scout_needed(settings, db) == (False, "")
    from jobradar.models import Source
    db.upsert_source(Source(id="scout_dead", name="Dead", kind="page", connector="page", url="https://x", added_by="scout"))
    for sid in ("himalayas", "scout_dead"):
        for _ in range(automation.MAX_FAILS):
            db.record_source_result(sid, ok=False, error="HTTP 500")
    hk = automation.housekeeping(db, [{"source_id": "himalayas", "status": "error", "error": "HTTP 500"}])
    enabled = {s.id: s.enabled for s in db.list_sources()}
    assert not enabled["scout_dead"] and enabled["himalayas"]      # seule la source du Scout est coupée
    assert hk["failing_sources"][0].startswith("himalayas")
    report = automation.run_report(hk)
    assert "Sources désactivées" in report and "échec répété" in report
    assert automation.run_report({"errors": [], "disabled_sources": []}) is None


def test_weekly_report_and_draft(settings, db):
    ingest([RawJob(source_id="t", title="Android Kotlin dev", company="A", location="Genève",
                   url="https://x/1").model_dump(mode="json")], db)
    run_analyst(settings, db, FakeProvider(), "fake")
    report = automation.weekly_report(settings, db)
    assert "bilan 7 jours" in report and "Genève" in report
    job_id = db.top_matches(limit=1)[0]["job_id"]
    assert automation.draft_application(settings, db, FakeProvider(), job_id) == "Rapport factice"


def test_seed_sync_keeps_scout_sources(settings, db):
    from jobradar.models import Source
    db.upsert_source(Source(id="scout_x", name="X", kind="page", connector="page", url="https://x", added_by="scout"))
    db.sync_seed_sources(settings.seed_sources())
    assert "scout_x" in {s.id for s in db.list_sources()}


def test_llm_outage_does_not_penalize_source(make_ctx, db):
    class FakeAnthropicError(Exception):
        pass
    FakeAnthropicError.__module__ = "anthropic._exceptions"

    class Boom:
        def fast(self):
            raise FakeAnthropicError("Connection error.")
    ctx = make_ctx(llm=Boom())
    out = collect_one({"source_id": "ws_geneve_kmp", "profile_id": None}, ctx)
    assert out["collect_log"][0]["status"] == "llm_error"
    assert {h["id"]: h for h in db.source_health()}["ws_geneve_kmp"]["fail_count"] == 0
