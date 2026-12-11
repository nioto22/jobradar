import email
from email.policy import default as default_policy

from conftest import FakeModel, FakeProvider, fixture, load_json

from jobradar.connectors import REGISTRY
from jobradar.connectors.email_alerts import _message_body, _sender_platform, clean_url
from jobradar.models import ExtractedJob, ExtractedJobs


def _source(db, sid):
    return next(s for s in db.list_sources() if s.id == sid)


def test_france_travail(make_ctx, settings, db):
    settings.france_travail_client_id = "id"
    settings.france_travail_client_secret = "secret"
    ctx = make_ctx({"access_token": (200, {"access_token": "tok", "expires_in": 1499}),
                    "offres/search": (206, load_json("france_travail.json"))})
    jobs = REGISTRY["france_travail"](_source(db, "france_travail"), settings.profile("paris_hybride"), ctx)
    # 2 mots-clés × 4 départements × 2 offres (le mock renvoie la même page)
    assert len(jobs) == 16
    j = jobs[0]
    assert j.title.startswith("Développeur Android Kotlin")
    assert j.company == "Acme Mobile" and "Paris" in j.location
    assert j.salary.startswith("Annuel")
    assert j.profile_hint == "paris_hybride"


def test_france_travail_skipped_without_keys(make_ctx, db, settings):
    from jobradar.connectors import SkipSource
    import pytest
    with pytest.raises(SkipSource):
        REGISTRY["france_travail"](_source(db, "france_travail"), settings.profile("paris_hybride"), make_ctx())


def test_adzuna_strips_html(make_ctx, settings, db):
    settings.adzuna_app_id, settings.adzuna_app_key = "a", "b"
    ctx = make_ctx({"api.adzuna.com/v1/api/jobs/ch/search/1": (200, load_json("adzuna.json"))})
    jobs = REGISTRY["adzuna"](_source(db, "adzuna_ch"), settings.profile("geneve"), ctx)
    assert jobs[0].title == "Senior Kotlin Multiplatform Engineer"
    assert jobs[0].salary == "120000–140000"
    assert jobs[0].company == "Swiss Bank SA"


def test_remoteok_skips_legal_notice(make_ctx, settings, db):
    ctx = make_ctx({"remoteok.com/api": (200, load_json("remoteok.json"))})
    jobs = REGISTRY["remoteok"](_source(db, "remoteok"), settings.profile("full_remote"), ctx)
    assert len(jobs) == 2   # 2 tags × 1 offre
    assert jobs[0].title == "Android Engineer (Kotlin)"
    assert jobs[0].remote_hint == "full_remote"
    assert "Kotlin Multiplatform" in jobs[0].description and "<p>" not in jobs[0].description


def test_himalayas(make_ctx, settings, db):
    ctx = make_ctx({"himalayas.app/jobs/api/search": (200, load_json("himalayas.json"))})
    jobs = REGISTRY["himalayas"](_source(db, "himalayas"), settings.profile("full_remote"), ctx)
    assert jobs[0].company == "Nomad Apps"
    assert jobs[0].location == "France, Germany"
    assert jobs[0].posted_at is not None


def test_rss_wwr(make_ctx, settings, db):
    ctx = make_ctx({"weworkremotely.com": (200, fixture("wwr.rss"))})
    jobs = REGISTRY["rss"](_source(db, "weworkremotely"), None, ctx)
    assert [j.company for j in jobs] == ["Mobile Crew", "Data Co"]
    assert jobs[0].title == "Senior Android Developer"
    assert jobs[0].remote_hint == "full_remote"


def test_serpapi_google_jobs(make_ctx, settings, db):
    settings.serpapi_key = "k"
    ctx = make_ctx({"serpapi.com": (200, load_json("serpapi.json"))})
    jobs = REGISTRY["serpapi_google_jobs"](_source(db, "google_jobs"), settings.profile("geneve"), ctx)
    assert len(jobs) == 2
    assert jobs[0].via == "LinkedIn"
    assert jobs[0].url.startswith("https://ch.linkedin.com/jobs/view/123456")


def test_page_connector_uses_llm_once_per_content(make_ctx, settings, db):
    from jobradar.models import Source
    src = Source(id="scout_cabinet", name="Cabinet", kind="page", connector="page",
                 url="https://cabinet.example/offres?q=kotlin")
    db.upsert_source(src)
    seen = {}

    def extract(messages):
        seen["content"] = messages[-1][1]
        return ExtractedJobs(jobs=[ExtractedJob(title="Développeur Android Kotlin", company=None,
                                                location="Genève", url="https://cabinet.example/jobs/android-kotlin-geneve-123")])
    llm = FakeProvider(FakeModel(extract_fn=extract))
    ctx = make_ctx({"robots.txt": (200, "User-agent: *\nDisallow: /admin"),
                    "cabinet.example/offres": (200, fixture("recruiter_page.html"))}, llm=llm)
    jobs = REGISTRY["page"](src, None, ctx)
    assert len(jobs) == 1 and jobs[0].via == "Cabinet"
    # liens relatifs résolus + scripts supprimés
    assert "https://cabinet.example/jobs/android-kotlin-geneve-123" in seen["content"]
    assert "var x" not in seen["content"]
    # 2e passage : contenu identique => pas d'appel LLM
    assert REGISTRY["page"](src, None, ctx) == []
    assert len(llm.model.calls) == 1


def test_page_connector_respects_robots(make_ctx, db):
    import pytest
    from jobradar.models import Source
    src = Source(id="scout_blocked", name="Blocked", kind="page", connector="page", url="https://blocked.example/jobs")
    ctx = make_ctx({"robots.txt": (200, "User-agent: *\nDisallow: /"),
                    "blocked.example/jobs": (200, "<html>jobs</html>")}, llm=FakeProvider())
    with pytest.raises(RuntimeError, match="robots"):
        REGISTRY["page"](src, None, ctx)


def test_email_helpers():
    msg = email.message_from_string(fixture("linkedin_alert.eml"), policy=default_policy)
    body = _message_body(msg)
    assert "Senior Android Engineer (KMP)" in body
    assert "linkedin.com/comm/jobs/view/4000000001" in body
    assert _sender_platform(msg["From"]) == "LinkedIn"
    assert clean_url("https://www.linkedin.com/comm/jobs/view/4000000001/?trackingId=abc") == \
        "https://www.linkedin.com/jobs/view/4000000001/"
    assert clean_url("https://x.ch/job/1?utm_source=mail&id=7") == "https://x.ch/job/1?id=7"


def test_env_values_ignore_misplaced_comments():
    from jobradar.config import clean_env_value
    assert clean_env_value("   # envoie /start") == ""
    assert clean_env_value("60        # seuil") == "60"
    assert clean_env_value('"a#b"') == "a#b"
    assert clean_env_value("12345:AB#C") == "12345:AB#C"
