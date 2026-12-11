"""Multi-instance: the fictional "exemple" instance reuses the engine with its own config."""
import json
import os

from conftest import ROOT, FakeProvider

from jobradar import config as config_mod
from jobradar.agents.analyst import evaluate, ingest, prefilter, run_analyst
from jobradar.config import Settings
from jobradar.db import Database
from jobradar.models import JobAnalysis, ProfileScore, RawJob

INSTANCE_CONFIG = ROOT / "instances" / "exemple" / "config"


def example_settings(tmp_path) -> Settings:
    s = Settings(config_dir=INSTANCE_CONFIG, data_dir=tmp_path, dry_run=True, anthropic_api_key="test")
    s.load_yaml()
    return s


def _analysis(**kw):
    base = dict(is_target_role=True, summary_fr="x", contract="CDI", remote_policy="onsite",
                profile_scores=[ProfileScore(profile_id=p, score=70, reason="ok") for p in ("lausanne_ch", "lyon_fr")])
    base.update(kw)
    return JobAnalysis(**base)


def _job(location, company="Logistik SA"):
    return {"location": location, "company": company, "raw": json.dumps({})}


def test_instance_config_loads(tmp_path):
    s = example_settings(tmp_path)
    assert [p.id for p in s.profiles] == ["lausanne_ch", "lyon_fr"]
    assert s.domain.work_rate_target == 80 and "S&OP" in s.domain.bonus_skills
    assert "Acme Logistique" in s.domain.exclude_companies
    assert "Camille Exemple" in s.candidate_profile() and "Acme Logistique" in s.scout_mission()
    assert {src.id for src in s.seed_sources()} >= {"france_travail", "adzuna_ch", "email_alerts", "ws_lausanne_supply"}
    assert not any(src.connector in ("remoteok", "remotive", "himalayas") for src in s.seed_sources())


def test_instance_prefilter(tmp_path):
    cfg = example_settings(tmp_path).prefilter
    keep = ["Supply Chain Manager", "Responsable Logistique (H/F)", "Head of Logistics",
            "Directeur des opérations", "Responsable approvisionnements", "Warehouse Manager"]
    drop = ["Cariste", "Développeur Android", "Sales Manager Logistics", "Comptable", "Opérateur logistique"]
    assert all(prefilter(t, "", cfg)[0] for t in keep)
    assert not any(prefilter(t, "", cfg)[0] for t in drop)


def test_instance_rules_zone_contract_company(tmp_path):
    s = example_settings(tmp_path)
    lsn, fr = s.profile("lausanne_ch"), s.profile("lyon_fr")
    assert evaluate(lsn, _analysis(), _job("Renens, VD"), s.domain)[1] == []
    assert evaluate(lsn, _analysis(), _job("Genève, GE"), s.domain)[1] == ["hors zone (Genève, GE)"]
    assert evaluate(fr, _analysis(), _job("69 - Villeurbanne"), s.domain)[1] == []
    assert evaluate(fr, _analysis(), _job("69 - Saint-Priest"), s.domain)[1] == []
    assert evaluate(fr, _analysis(), _job("38 - Grenoble"), s.domain)[1] == ["hors zone (38 - Grenoble)"]
    assert "contrat CDD" in evaluate(lsn, _analysis(contract="CDD"), _job("Lausanne"), s.domain)[1]
    assert evaluate(lsn, _analysis(contract="interim"), _job("Lausanne"), s.domain)[1] == []
    assert "entreprise exclue" in evaluate(lsn, _analysis(), _job("Lausanne", "Acme Logistique SA"), s.domain)[1]


def test_instance_work_rate_salary_and_bonus(tmp_path):
    s = example_settings(tmp_path)
    lsn = s.profile("lausanne_ch")
    base = evaluate(lsn, _analysis(), _job("Lausanne"), s.domain)[0]
    assert base == 70
    ok = evaluate(lsn, _analysis(work_rate_min=80, work_rate_max=100), _job("Lausanne"), s.domain)
    assert ok[0] == 75 and "80-100 % compatible" in ok[2]
    full = evaluate(lsn, _analysis(work_rate_min=100, work_rate_max=100), _job("Lausanne"), s.domain)
    assert full[0] == 60 and full[1] == [] and "80 % à négocier" in full[2]      # pénalisé, pas bloqué
    low = evaluate(lsn, _analysis(salary_max_fte=95000, salary_currency="CHF"), _job("Lausanne"), s.domain)
    assert low[0] == 55 and "< attente" in low[2]
    eur = evaluate(lsn, _analysis(salary_max_fte=95000, salary_currency="EUR"), _job("Lausanne"), s.domain)
    assert eur[0] == 70                                            # autre devise : pas de comparaison
    bonus = evaluate(lsn, _analysis(bonus_skills_found=["S&OP", "SAP", "WMS"]),
                     _job("Lausanne"), s.domain)
    assert bonus[0] == 78                                          # +4 × 2 maximum


def test_instance_prompt_uses_domain(tmp_path):
    s = example_settings(tmp_path)
    db = Database(s.db_path)
    ingest([RawJob(source_id="t", title="Head of Logistics", company="Logistik SA", location="Renens",
                   url="https://x/1", description="S&OP, WMS, 80-100 %").model_dump(mode="json")], db)
    provider = FakeProvider()
    provider.model.analysis_fn = lambda m: _analysis(city="Renens", country="ch")
    stats = run_analyst(s, db, provider, "fake")
    assert stats["analyzed"] == 1
    system = provider.model.calls[0][1][0][1]
    assert "supply chain" in system and "S&OP" in system and "Android" not in system
    assert db.pending_notifications(60, 10)[0]["profile_id"] == "lausanne_ch"


def test_from_env_instance_isolation(tmp_path):
    """API keys are inherited from the root .env, never Telegram nor the IMAP label."""
    root = tmp_path / "root"
    inst = root / "instances" / "demo"
    (inst / "config").mkdir(parents=True)
    for f in ("profiles.yaml", "sources.yaml"):
        (inst / "config" / f).write_text((INSTANCE_CONFIG / f).read_text(encoding="utf-8"), encoding="utf-8")
    (root / ".env").write_text("ANTHROPIC_API_KEY=sk-root\nTELEGRAM_BOT_TOKEN=root-bot\nTELEGRAM_CHAT_ID=1\n"
                               "IMAP_FOLDER=JobAlerts\nIMAP_USER=me@example.com\n")
    (inst / ".env").write_text("TELEGRAM_BOT_TOKEN=demo-bot\nIMAP_FOLDER=JobAlerts-Demo\n")
    keys = ["ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IMAP_FOLDER", "IMAP_USER",
            "JOBRADAR_CONFIG_DIR", "JOBRADAR_DATA_DIR", "JOBRADAR_INSTANCE"]
    saved = {k: os.environ.pop(k, None) for k in keys}
    old_root = config_mod.ROOT
    try:
        config_mod.ROOT = root
        s = Settings.from_env(instance="demo")
        assert s.anthropic_api_key == "sk-root"              # hérité
        assert s.imap_user == "me@example.com"                  # hérité
        assert s.telegram_token == "demo-bot"                 # propre à l'instance
        assert s.telegram_chat_id is None                     # PAS hérité du bot principal
        assert s.imap_folder == "JobAlerts-Demo"
        assert s.data_dir == inst / "data" and s.config_dir == inst / "config"
    finally:
        config_mod.ROOT = old_root
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
