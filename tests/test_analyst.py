import json

from conftest import FakeModel, FakeProvider, default_analysis

from jobradar.agents.analyst import evaluate, ingest, prefilter, run_analyst
from jobradar.models import JobAnalysis, ProfileScore, RawJob


def _raw(**kw):
    base = dict(source_id="test", title="Développeur Android Kotlin", company="Acme", location="Paris",
                url="https://x/1", description="Kotlin Compose")
    base.update(kw)
    return RawJob(**base)


def test_fingerprint_dedupes_across_sources():
    a = _raw(title="Développeur Android Kotlin (H/F)", company="Acme SAS", source_id="ft")
    b = _raw(title="developpeur android kotlin", company="ACME", source_id="adzuna", url="https://y/2")
    c = _raw(title="Développeur iOS", company="Acme")
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()


def test_ingest_merges_duplicates(db):
    jobs = [_raw().model_dump(mode="json"),
            _raw(source_id="other", url="https://y/2", description="Beaucoup plus long " * 20).model_dump(mode="json")]
    new_ids, dupes = ingest(jobs, db)
    assert len(new_ids) == 1 and dupes == 1
    assert len(db.job_sources(new_ids[0])) == 2
    assert db.get_job(new_ids[0])["description"].startswith("Beaucoup plus long")   # description la plus riche gardée


def test_prefilter():
    assert prefilter("Senior Android Engineer", "")[0]
    assert prefilter("Développeur Kotlin Multiplatform", "")[0]
    assert prefilter("Développeur mobile", "Kotlin et Compose")[0]
    assert not prefilter("Développeur mobile", "Nous cherchons un expert Swift et SwiftUI pour notre app iPhone. " * 10)[0]
    assert not prefilter("Stage développeur Android", "")[0]
    assert not prefilter("Comptable", "tenue des comptes")[0]
    assert prefilter("Software Engineer", "Our stack: Kotlin, Android, KMP")[0]


def _analysis(**kw):
    base = dict(is_mobile_android_role=True, summary_fr="x", contract="CDI", remote_policy="hybrid",
                profile_scores=[ProfileScore(profile_id=p, score=70, reason="ok")
                                for p in ("geneve", "paris_hybride", "full_remote")])
    base.update(kw)
    return JobAnalysis(**base)


def _job(location, remote_hint=None):
    return {"location": location, "raw": json.dumps({"remote_hint": remote_hint})}


def test_rules_paris_max_two_days(settings):
    paris = settings.profile("paris_hybride")
    ok = evaluate(paris, _analysis(onsite_days_per_week=2, kmp=True), _job("75 - Paris 9e Arrondissement"))
    assert ok[1] == [] and ok[0] == 74        # 70 + 4 (bonus KMP)
    ko = evaluate(paris, _analysis(onsite_days_per_week=3), _job("Paris"))
    assert ko[1] == ["3 j/sem sur site"]
    unknown = evaluate(paris, _analysis(onsite_days_per_week=None), _job("Paris"))
    assert unknown[1] == [] and unknown[0] == 60
    onsite = evaluate(paris, _analysis(remote_policy="onsite"), _job("Paris"))
    assert "100 % sur site" in onsite[1]


def test_rules_geneva_area(settings):
    gva = settings.profile("geneve")
    assert evaluate(gva, _analysis(), _job("Plan-les-Ouates, Genève"))[1] == []
    assert evaluate(gva, _analysis(), _job("Saint-Julien-en-Genevois"))[1] == []
    assert evaluate(gva, _analysis(), _job("Zürich"))[1] == ["hors zone (Zürich)"]
    # full remote outside the area is the full_remote profile's job, not Geneva's
    assert evaluate(gva, _analysis(remote_policy="full_remote"), _job("Zürich"))[1] == ["hors zone (Zürich)"]


def test_location_profiles_block_full_remote_jobs_outside_area(settings):
    """Regression: Madrid and Lille full-remote offers passed the geneve profile (dry run 2026-11-30)."""
    remote = _analysis(remote_policy="full_remote", remote_region="Europe")
    for profile_id in ("geneve", "paris_hybride"):
        profile = settings.profile(profile_id)
        for where in ("Madrid, Spain (Remote)", "Lille (télétravail)"):
            assert evaluate(profile, remote, _job(where, remote_hint="full_remote"))[1] == [f"hors zone ({where})"]
    # still scored by full_remote, and an in-area remote job still passes its location profile
    assert evaluate(settings.profile("full_remote"), remote, _job("Madrid, Spain (Remote)"))[1] == []
    assert evaluate(settings.profile("geneve"), remote, _job("Genève (remote)"))[1] == []


def test_rules_full_remote(settings):
    remote = settings.profile("full_remote")
    assert evaluate(remote, _analysis(remote_policy="full_remote", remote_region="Europe"), _job("Remote"))[1] == []
    assert evaluate(remote, _analysis(remote_policy="hybrid"), _job("Paris"))[1] == ["pas full remote"]
    us = evaluate(remote, _analysis(remote_policy="full_remote", remote_region="US only"), _job("Remote"))
    assert us[1] and "US only" in us[1][0]
    unsure = evaluate(remote, _analysis(remote_policy="unknown"), _job("Remote", remote_hint="full_remote"))
    assert unsure[1] == [] and unsure[0] == 70


def test_rules_generic_blockers(settings):
    paris = settings.profile("paris_hybride")
    assert "hors métier visé" in evaluate(paris, _analysis(is_mobile_android_role=False, onsite_days_per_week=1), _job("Paris"))[1]
    assert "stage" in evaluate(paris, _analysis(contract="stage", onsite_days_per_week=1), _job("Paris"))[1]


def test_run_analyst_end_to_end(settings, db):
    ingest([_raw(title="Senior Android Kotlin Multiplatform", location="Genève").model_dump(mode="json"),
            _raw(title="Comptable", company="Other", url="https://z").model_dump(mode="json")], db)
    provider = FakeProvider(FakeModel())
    stats = run_analyst(settings, db, provider, model_name="fake")
    assert stats["filtered"] == 1 and stats["analyzed"] == 1
    pending = db.pending_notifications(settings.notify_threshold, 10)
    assert len(pending) == 1 and pending[0]["profile_id"] == "geneve"
    # le prompt système contient le profil candidat et les profils
    system = provider.model.calls[0][1][0][1]
    assert "Kotlin Multiplatform" in system and "paris_hybride" in system


def test_run_analyst_respects_llm_cap(settings, db):
    settings.max_llm_jobs_per_run = 2
    ingest([_raw(title=f"Android Kotlin dev {i}", url=f"https://x/{i}").model_dump(mode="json") for i in range(5)], db)
    stats = run_analyst(settings, db, FakeProvider(), "fake")
    assert stats["analyzed"] == 2 and stats["backlog"] == 3
    assert len(db.jobs_with_status("new")) == 3


def test_errors_are_requeued_and_run_aborts_fast(settings, db):
    ingest([_raw(title=f"Android Kotlin dev {i}", url=f"https://x/{i}").model_dump(mode="json") for i in range(6)], db)

    def boom(messages):
        raise RuntimeError("not scoped to a workspace")
    stats = run_analyst(settings, db, FakeProvider(FakeModel(analysis_fn=boom)), "fake")
    assert stats["errors"] == 3 and stats["aborted"]          # arrêt après 3 échecs consécutifs
    stats = run_analyst(settings, db, FakeProvider(), "fake")  # clé corrigée
    assert stats["requeued"] == 3 and stats["analyzed"] == 6


def test_analysis_accepts_json_string_lists():
    a = JobAnalysis.model_validate({
        "is_mobile_android_role": True, "summary_fr": "x", "stack": "Kotlin, Compose",
        "profile_scores": '[{"profile_id": "geneve", "score": 80, "reason": "ok"}]', "red_flags": "[]"})
    assert a.profile_scores[0].score == 80 and a.stack == ["Kotlin", "Compose"] and a.red_flags == []


def test_stringified_scores_are_decoded_never_split_into_fragments():
    """Regression: 5 analyses failed with '14 validation errors' when profile_scores came back as a
    JSON string that json.loads rejected, and the comma fallback split it into fragments."""
    import pytest
    from pydantic import ValidationError
    trailing = '[{"profile_id": "geneve", "score": 82, "reason": "ok"}]\n</parameter>'
    a = JobAnalysis.model_validate({"is_target_role": True, "summary_fr": "x", "profile_scores": trailing})
    assert [(s.profile_id, s.score) for s in a.profile_scores] == [("geneve", 82)]
    with pytest.raises(ValidationError) as err:
        JobAnalysis.model_validate({"is_target_role": True, "summary_fr": "x",
                                    "profile_scores": '[{"profile_id": "geneve", "score": 82,'})
    assert err.value.error_count() == 1 and "unparseable JSON" in str(err.value)


def test_malformed_analysis_is_retried_once(settings, db):
    ingest([_raw(title="Senior Android Kotlin", location="Genève").model_dump(mode="json")], db)
    calls = []

    def flaky(messages):
        calls.append(1)
        if len(calls) == 1:
            return JobAnalysis.model_validate({"is_target_role": True, "summary_fr": "x", "profile_scores": "[{"})
        return default_analysis(messages)
    stats = run_analyst(settings, db, FakeProvider(FakeModel(analysis_fn=flaky)), "fake")
    assert len(calls) == 2 and stats["analyzed"] == 1 and stats["errors"] == 0
