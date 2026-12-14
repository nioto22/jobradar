# Prompt: configure JobRadar

> Install the project first (`docs/prompts/install.md`). Then paste this whole file into your AI coding
> assistant, or type "Read docs/prompts/configure.md and follow it".

You are helping me configure JobRadar for my own job search. Talk to me in the language I write in. You will ask
me a short series of questions, then write the configuration files as drafts for me to review.

## Rules

- **No secrets in this chat.** Never ask for the value of a key, token or password. Ask which ones I have, then
  tell me which `.env` variable to fill in myself.
- **Never display `.env`.** Do not open it, `cat` it or run `docker compose config`, which prints its values. To
  see which variables are filled, use `sed -n 's/^\([A-Z_]*\)=..*/\1/p' .env`, which prints names only.
- **I run `doctor` myself**, in a separate terminal. When a check fails, its error message can contain a key or
  the bot token. The logs of a real run can too. If I want to share an error, remind me to remove the URL first.
- **Only use options that exist.** The models silently ignore unknown keys, so an invented option looks fine and
  does nothing. The allowed keys are listed below and defined in `jobradar/models.py`. If I ask for something
  JobRadar cannot do, say so and offer the closest thing it can do.
- **Do not invent anything about me.** If a fact is missing from `candidate.md`, ask or leave it out.
- Do not change the code. Do not commit or push: the finished files contain personal data.

Before the first question, read `README.md`, `.env.example`, `config/`, `instances/exemple/config/`,
`jobradar/models.py` and the `prefilter` and `evaluate` functions in `jobradar/agents/analyst.py`.

## 1. Ask

Ask one round at a time and wait for my answer. Skip what I already told you, and propose a default when there is
a sensible one.

1. **Role.** Which job titles do I want, at what level? Which neighbouring jobs are acceptable but less
   interesting? Which ones look similar but must be rejected?
2. **Places and remote work.** Which towns or areas? For each one: on site is fine, at most N office days a week,
   or fully remote only? Each combination becomes one search profile. Suggest three profiles at most.
3. **Conditions.** Which contracts among `CDI`, `CDD`, `freelance`, `portage`, `interim`? Minimum yearly gross
   salary (full-time equivalent) and currency? Part-time target in %, if any? Companies to exclude, such as my
   current employer?
4. **Background.** A short summary of my experience, main skills and languages, the two to five skills that should
   earn an offer bonus points, and anything an application message must never say. Tell me that this text is sent
   to the Anthropic API with each offer, and that my name is optional.
5. **Sources and keys.** Show the table below, limited to the rows that fit my places and remote choices. For each
   one, ask whether I have the key, want to create it, or skip it.
6. **Notifications and budget.** Telegram, or console only? Telegram is the only channel: there is no e-mail, Slack
   or push option. Console only means that I start each run by hand, and that a run prints the best offers again
   each time, because only Telegram marks them as sent. Keep the defaults (notify from 60, 🔥 from 80, collect every 180 minutes) unless I object. Which
   time zone? Which contact address may be shown to the sites JobRadar visits?

| Connector | Covers | Needs in `.env` |
|---|---|---|
| `france_travail` | France | `FRANCE_TRAVAIL_CLIENT_ID`, `FRANCE_TRAVAIL_CLIENT_SECRET` (free) |
| `adzuna` | one country per source, `url: fr` or `url: ch` in the examples | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` (free) |
| `remotive`, `remoteok`, `himalayas` | fully remote jobs | nothing |
| `rss` | one job feed, such as We Work Remotely | nothing |
| `serpapi_google_jobs` | Google Jobs, including LinkedIn and Indeed listings | `SERPAPI_KEY` (limited free quota) |
| `email_alerts` | alerts I create on LinkedIn, jobs.ch, WTTJ and others | `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_FOLDER`, and Claude |
| `web_search` | public pages found by Claude | `ANTHROPIC_API_KEY`, paid per search |
| `page` | a recruiter's results page that allows robots and works without JavaScript | `ANTHROPIC_API_KEY` |

Then summarise my answers in a few lines and wait for my OK before you write files.

Mention these limits when they concern me:

- Internships and apprenticeships are always rejected.
- The salary floor lowers the score and never blocks an offer. Day rates have no setting: put them in
  `candidate.md`.
- Remote offers limited to the Americas or APAC are rejected for fully remote profiles.
- Offer summaries, bot messages and commands are in French.
- Planned runs stop between 22:00 and 07:00, and no setting changes that.

## 2. Choose where the files go

- **Main setup (default):** `config/` and `.env` at the root. The examples in `config/` stay in the git history.
  Use this unless I say otherwise.
- **Additional person on an install that already works:** copy `instances/exemple/config/` to
  `instances/<name>/config/` and work there. Create `instances/<name>/.env` with only `TELEGRAM_BOT_TOKEN=`,
  `TELEGRAM_CHAT_ID=` and `IMAP_FOLDER=`. Do not add empty API key lines to it: they would hide the shared keys
  of the root `.env`. Add `-i <name>` to every command. For Docker, follow the commented service
  in `docker-compose.yml`.

Run `git status --short` first. If the target files already have local changes, ask before you replace them.

If `data/jobradar.sqlite` already exists, tell me. Sources stay active in that database after they leave
`sources.yaml`. To retire one, keep its entry with `enabled: false`. Never delete the database: it holds my
feedback.

## 3. Write the drafts

### `profiles.yaml`

Top-level keys: `domain`, `profiles`, `prefilter`.

**`domain`** accepts: `name`, `role_label`, `bonus_skills`, `bonus_points`, `scoring_guide`, `red_flags_hint`,
`summary_hint`, `extract_hint`, `probe_regex`, `work_rate_target`, `work_rate_penalty`, `exclude_companies`.

- The defaults in the code target an Android / Kotlin developer. For any other job, fill in every text field, plus
  `bonus_skills` and `probe_regex`.
- Leave out `work_rate_target` unless I want part-time work.

Each item of **`profiles`** accepts: `id`, `label`, `emoji`, `description`, `keywords`, `location`, `remote`,
`max_onsite_days`, `contract_types`, `salary_floor`, `connector_params`.

- `id`: short, lowercase, no spaces or accents. It is also typed in Telegram: `/run paris`.
- `description`: full sentences with my fine criteria. Claude reads it to score offers.
- `remote`: `onsite_ok`, `hybrid_max` (with `max_onsite_days`) or `full_remote`.
- `location`: `{label, country, aliases}`, or `null` for no geographic limit. Use `null` for fully remote. An
  offer whose place matches no alias is rejected, so list the nearby towns too. Accents and capitals do not matter.
- `contract_types`: only the five values from question 3, spelled exactly like that.
- `salary_floor`: `{amount_fte: 50000, currency: EUR}`, or leave it out.
- `connector_params`: optional, per connector:
  - `france_travail`: `departements` (quoted strings), `keywords`, `publieeDepuis` (days)
  - `adzuna`: `where`, `distance` (km), `keywords`, `max_days_old`
  - `remotive` and `himalayas`: `search_terms`; `remoteok`: `tags`
  - `serpapi_google_jobs`: `queries`, `location`, `gl`, `hl`, `ltype` (1 = remote)

**`prefilter`** is a free regex filter that runs before any Claude call. If it is wrong, good offers disappear
without a trace. Unless I am an Android developer, set all four lists, because a missing one falls back to its
Android default: `strong` (title is on target), `weak` (title is close, kept if the description matches `strong` or
is very short), `title_any` (words a title needs when only the description matches) and `exclude` (rejected on
title). Write regexes in single quotes and cover the languages my offers come in.

### `sources.yaml`

Each source accepts: `id`, `name`, `kind`, `connector`, `url`, `query`, `params`, `profiles`, `category`,
`min_interval_hours`, `enabled`, `notes`, `attribution`.

- `kind` is `api`, `rss`, `email`, `page` or `web_search`. Start from the entries in the examples.
- `profiles` lists profile ids, or `["*"]`. Replace every id from the example.
- Keep the example `min_interval_hours`, which respect each service's quota, and keep `attribution`.
- Use remote job boards only if I have a fully remote profile.
- Write one `web_search` query per profile to begin with. Each runs once a day and costs money.
- Leave recruiter pages to the Scout agent, which tests a page before adding it.

### `candidate.md` and `scout.md`

- `candidate.md`: keep the sections of the template, replace every `[bracket]`, and delete the lines I cannot fill.
- `scout.md`: recruiters, job boards and company career pages in my field. Never list LinkedIn, Indeed or Glassdoor
  as a page to read: those go through e-mail alerts.

### `.env`

If it is missing, copy `.env.example`. Otherwise edit single lines in place without displaying the file.

- You may set `TZ`, `CONTACT_EMAIL`, `IMAP_HOST`, `IMAP_FOLDER`, `NOTIFY_THRESHOLD`, `HOT_THRESHOLD`,
  `MAX_LLM_JOBS_PER_RUN`, `MAX_NOTIFICATIONS_PER_RUN`, `COLLECT_INTERVAL_MIN` and `SCOUT_EVERY_DAYS`.
- Leave every secret and account variable empty. Do not write `your-key-here`: any text counts as a real key and
  the source would fail instead of being skipped.

## 4. Check the drafts

Write ten realistic titles that should pass the filter and ten that should not, in the languages of my market. Put
them in this script and run it. With Docker, replace `python -` with
`docker compose run --rm -T -e JOBRADAR_DATA_DIR=/tmp/check jobradar python -`.

```bash
JOBRADAR_DATA_DIR="$(mktemp -d)" python - <<'EOF'
import yaml
from jobradar.agents.analyst import prefilter
from jobradar.config import Settings
from jobradar.connectors import REGISTRY
from jobradar.models import Domain, Location, Profile, SalaryFloor, Source

INSTANCE = None   # or "<name>" (not with Docker)
KEEP = ["..."]    # titles that must pass
DROP = ["..."]    # titles that must be rejected

PARAMS = {
    "france_travail": {"departements", "keywords", "publieeDepuis"},
    "adzuna": {"where", "distance", "keywords", "max_days_old"},
    "remotive": {"search_terms"}, "himalayas": {"search_terms"}, "remoteok": {"tags"},
    "serpapi_google_jobs": {"queries", "location", "gl", "hl", "ltype"},
}
CONTRACTS = {"CDI", "CDD", "freelance", "portage", "interim"}
problems = []

def keys(where, data, allowed):
    problems.extend(f"{where}: unknown key {k}" for k in set(data or {}) - set(allowed))

s = Settings.from_env(instance=INSTANCE)   # fails here if a required field is missing or has the wrong type
raw = yaml.safe_load((s.config_dir / "profiles.yaml").read_text("utf-8"))
keys("profiles.yaml", raw, {"domain", "profiles", "prefilter"})
keys("domain", raw.get("domain"), Domain.model_fields)
keys("prefilter", raw.get("prefilter"), {"strong", "weak", "title_any", "exclude"})
for p in raw["profiles"]:
    keys(p["id"], p, Profile.model_fields)
    keys(p["id"] + ".location", p.get("location"), Location.model_fields)
    keys(p["id"] + ".salary_floor", p.get("salary_floor"), SalaryFloor.model_fields)
    keys(p["id"] + ".connector_params", p.get("connector_params"), PARAMS)
    for name, params in (p.get("connector_params") or {}).items():
        keys(f"{p['id']}.{name}", params, PARAMS.get(name, ()))
    problems += [f"{p['id']}: unknown contract {c}" for c in set(p.get("contract_types", [])) - CONTRACTS]

sources = s.seed_sources()
ids = [x.id for x in sources]
problems += [f"duplicate source id {i}" for i in sorted(set(ids)) if ids.count(i) > 1]
for item in yaml.safe_load((s.config_dir / "sources.yaml").read_text("utf-8"))["sources"]:
    keys(item["id"], item, set(Source.model_fields) - {"added_by"})
for x in sources:
    if x.connector not in REGISTRY:
        problems.append(f"{x.id}: unknown connector {x.connector}")
    problems += [f"{x.id}: unknown profile {i}" for i in x.profiles if i != "*" and not s.profile(i)]

problems += [f"filter rejects: {t}" for t in KEEP if not prefilter(t, "", s.prefilter)[0]]
problems += [f"filter lets through: {t}" for t in DROP if prefilter(t, "", s.prefilter)[0]]
print("\n".join(problems) or "Configuration OK")
EOF
```

Fix the drafts until it prints `Configuration OK`. Do not weaken the lists of titles to get there.

Then show me `git diff config/` (or the new instance folder) file by file, and explain the choices you made for me:
the filter words, the towns, the scoring guide. Change what I ask for, and run the check again.

## 5. Hand over

Give me this list, with only the keys and services I chose:

1. The `.env` variables I must fill in, and where to create each key (the README has the links). For IMAP, I need
   an app password, never my main password.
2. `python -m jobradar doctor`, which I run in my own terminal. It makes two very small Claude calls.
3. The first real run, still without Telegram: `python -m jobradar run --dry-run --no-scout`. It calls Claude and
   costs a little, up to `MAX_LLM_JOBS_PER_RUN` offers plus the web searches. I can check the scores before going on.
4. If I chose Telegram: create the bot with `@BotFather` and fill in `TELEGRAM_BOT_TOKEN`. Start the service, send
   `/start` to the bot, copy the number it answers into `TELEGRAM_CHAT_ID` and start the service again.
   With Docker, use `docker compose up -d` for that: `docker compose restart` does not read `.env` again.
5. The service: `python -m jobradar serve`, or `docker compose up -d --build`. It needs the Telegram token. The
   first full run also starts the Scout agent. If I chose console only, I run step 3 whenever I want instead.

With Docker, steps 2 and 3 become `docker compose run --rm jobradar python -m jobradar …`.

Finish with a reminder: `candidate.md` now holds personal data, so these files must not go to a public repository
or fork.
