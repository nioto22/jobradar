# Prompt: install JobRadar

> Open your AI coding assistant in the cloned repository, then paste this whole file, or type
> "Read docs/prompts/install.md and follow it".

You are helping me install JobRadar, the project in the current directory. Talk to me in the language I
write in. The goal is a working install, passing tests and one demo run that costs nothing and sends
nothing. Configuring my own job search comes afterwards, with `docs/prompts/configure.md`.

## Rules

- Read `README.md`, `.env.example`, `docker-compose.yml` and `jobradar/__main__.py` before you run anything.
  If they contradict this prompt, they win: tell me what differs.
- Never ask me to paste a key, token or password into this chat. No key is needed to install.
- If a `.env` file already exists, do not print, read or overwrite it.
- Ask before you install system software or stop, remove or replace a container, image or process.
- When a command fails, show me the error and find the cause before you try something else.
- Do not start `python -m jobradar serve` or `docker compose up`. They need a Telegram bot token and my own
  settings, and without the token the container restarts in a loop.
- Do not commit or push.

## 1. Check the machine

Check these and give me a short summary:

- the current directory is the JobRadar repository (`jobradar/`, `config/` and `docker-compose.yml` exist);
- the operating system, and whether `python3 --version` is 3.12 or newer;
- whether Docker runs (`docker info`) and `docker compose version` answers;
- whether a container named `jobradar` already exists (`docker ps -a --filter name=jobradar`). The compose file
  always uses that container name and the image tag `jobradar:latest`, so building here would replace the image
  of another install. If there is one, stop and ask me.

Then ask me one question: **Python or Docker?** Recommend Python to try the project on a computer, and Docker
for a machine that stays on (Raspberry Pi 4/5, VPS). If only one is available, use it and say so.

## 2. Create the local files

Create `.env` only if it is missing, and leave the key lines empty:

```bash
[ -f .env ] || cp .env.example .env
chmod 600 .env
mkdir -p data
```

Confirm that git ignores both: `git check-ignore .env data/` must print the two paths.

## 3A. Python

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt  # includes requirements.txt
python -m pytest -q
```

All tests must pass. They use recorded responses and a fake LLM: no key, no cost.

Then the demo run:

```bash
ANTHROPIC_API_KEY= JOBRADAR_DATA_DIR="$(mktemp -d)" \
  python -m jobradar run --dry-run --no-scout --profile full_remote
```

## 3B. Docker

The image does not contain the tests, so run them in a throwaway container:

```bash
docker run --rm -v "$PWD":/src:ro -w /src -e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim \
  sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
```

Then build the image and do the demo run:

```bash
docker compose build
docker compose run --rm -e ANTHROPIC_API_KEY= -e JOBRADAR_DATA_DIR=/tmp/demo jobradar \
  python -m jobradar run --dry-run --no-scout --profile full_remote
```

On Linux, the container runs as user id 1000. If `id -u` prints something else, tell me that `data/` must be
writable by user 1000 before the real start, and let me choose how to do it.

## Why the demo command looks like that

Keep every part of it:

- `ANTHROPIC_API_KEY=` (empty) turns the LLM off for this run, even if a key is exported in my shell or present
  in `.env`. `--dry-run` alone does **not** prevent Claude calls: it only prints notifications instead of sending
  them to Telegram.
- `JOBRADAR_DATA_DIR` points to a temporary folder. Sources are stored in the database and stay active there
  after they leave `sources.yaml`, so the example Android sources must not end up in my real `data/`.
- `--no-scout` skips the agent that looks for new sources.
- `--profile full_remote` uses the example profile whose job boards need no key.

In Windows PowerShell, set the two variables with `$env:` first and remove them afterwards. PowerShell may delete
a variable set to an empty string. If so, check that no Anthropic key is set in the shell or in `.env`.

## 4. Read the result with me

The run ends with a JSON report. Explain mine in plain words:

- `collected` is above 0: We Work Remotely, Remotive, Remote OK and Himalayas answered. These are live requests,
  so the numbers change from day to day.
- `duplicates` were merged and `filtered` were dropped by the free keyword filter.
- `analyzed` and `sent` are 0, because there is no LLM in this run. The log line "Pas de LLM : N annonces restent
  en attente d'analyse" gives the number of offers that would go to Claude.
- `skipped` lists the sources that need a key or the LLM. That is normal here.

If `collected` is 0, look at `errors` and check network access before you blame the install.

## 5. Finish

Tell me what was installed and where, the test result, the demo numbers, and anything you could not check.
Then point me to the next step: "Read docs/prompts/configure.md and follow it".
