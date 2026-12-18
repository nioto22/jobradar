# JobRadar — veille emploi : une chaîne fixe et un agent, le Scout

Chaîne **LangGraph + Claude API** qui surveille en continu les offres d'emploi correspondant à
**ton** profil, les fait noter par Claude et te les pousse sur **Telegram** avec un score et des boutons de feedback.

🌐 Page de présentation : https://nioto22.github.io/jobradar/

Le métier visé, les zones et les critères se règlent dans `config/`. La configuration fournie est un
**exemple** : un développeur Android / Kotlin Multiplatform avec 3 profils de recherche.

| Profil (exemple) | Critères durs appliqués |
|---|---|
| 🇨🇭 `geneve` | Grand Genève (Genève, Nyon, Genevois français), sur site / hybride OK |
| 🗼 `paris_hybride` | Paris + petite couronne, **≤ 2 j/sem sur site** |
| 🌍 `full_remote` | 100 % remote compatible France/CET (pas de « US only ») |

Un second exemple, totalement fictif, montre un autre métier (supply chain, Lausanne / Lyon, 80 %) :
`instances/exemple/`.

---

## Architecture

```mermaid
flowchart LR
    START((start)) --> SUP[🤖 Automatisation<br/>superviseur]
    SUP -- sources périmées /<br/>profil à sec --> SCOUT[🛰️ Scout<br/>ReAct + web_search]
    SUP --> PLAN[📋 Récupération<br/>plan]
    SCOUT --> PLAN
    PLAN -- Send ×N<br/>en parallèle --> COL[🧲 collect<br/>1 connecteur = 1 outil]
    COL --> ANA[🔬 Étude<br/>dédup · préfiltre · LLM · règles]
    ANA --> NOT[📨 Notification<br/>Telegram]
    NOT --> AUTO[🤖 Automatisation<br/>santé · rapport]
    AUTO --> END((end))
    TG[📱 Bot Telegram<br/>commandes · feedback · cron] -. déclenche .-> START
    NOT -. boutons 👍👎✅✍️ .-> TG
    TG -. feedback .-> ANA
```

Un seul composant est un agent au sens fort : le **Scout**, qui choisit lui-même ses recherches et ses outils.
Le reste est une chaîne fixe, volontairement, pour rester vérifiable : Claude n'y est appelé que pour lire
(extraire les offres d'une page, d'un e-mail ou d'une recherche web, les noter) ou rédiger un brouillon.

| Étape | Rôle | Techno |
|---|---|---|
| **Scout** (recherche de sources) | Découvre cabinets, chasseurs de têtes, job boards, pages carrières ; teste chaque page (`robots.txt`, rendu sans JS, présence d'offres) ; ajoute des sources `page` ou des requêtes `web_search` ; recommande des alertes e-mail ; désactive les sources mortes. Tourne 1×/semaine ou quand un profil est « à sec ». | Sous-graphe ReAct LangGraph (`agent ⇄ ToolNode`), outil serveur `web_search` de Claude, Sonnet |
| **Récupération** | Planifie les couples *source × profil* dus (quotas respectés) puis les exécute **en parallèle** via `Send`. | Connecteurs : France Travail, Adzuna FR/CH, Remotive, Remote OK, Himalayas, RSS, Google Jobs (SerpAPI), alertes e-mail IMAP, pages de cabinets, recherche web |
| **Étude** | Déduplication inter-sources, pré-filtre regex gratuit, **analyse structurée** (remote réel, jours sur site, compétences clés, contrat, salaire/TJM, taux d'activité, red flags, score par profil), puis **règles déterministes** (zone, jours sur site, full remote, contrat, entreprises exclues). Tes derniers avis (👍, 👎, ✅ Postulé) sont rappelés à Claude à chaque analyse. | Haiku 4.5 + `with_structured_output(JobAnalysis)` |
| **Notification** | Message Telegram HTML : score par profil, 🔥 au-dessus du seuil, résumé, liens sources (attributions incluses), boutons 👍 / 👎 / ✅ Postulé / ✍️ Brouillon. | Bot API Telegram |
| **Automatisation** | Superviseur (déclenche le Scout), santé des sources (après 5 échecs consécutifs, une source ajoutée par le Scout est désactivée ; une source de `sources.yaml` n'est pas coupée automatiquement, seulement signalée), rapports, planification toutes les 3 h (hors 22h-7h), bilan hebdo, commandes Telegram, **brouillon de candidature** personnalisé. | python-telegram-bot + JobQueue, Sonnet |

### Approche légale : LinkedIn et chasseurs de têtes sans scraping
Les CGU de LinkedIn interdisent le scraping. JobRadar **n'a aucun connecteur qui charge des pages LinkedIn** ;
il couvre ces offres autrement :
1. **Alertes e-mail** que tu crées toi-même (LinkedIn, jobs.ch, jobup.ch, WTTJ, Free-Work, Malt, APEC…),
   lues en IMAP en **lecture seule** (`readonly`, `BODY.PEEK` : les mails restent non lus) ;
2. **Google Jobs via SerpAPI**, un service payant/à quota qui renvoie les offres indexées par Google
   (dont des liens LinkedIn / jobs.ch / Indeed) — JobRadar ne visite pas ces liens ;
3. **Recherche web Claude** (outil serveur `web_search` d'Anthropic) sur les pages publiques indexées
   (`site:linkedin.com/jobs/view …`) : c'est Anthropic qui exécute la recherche, pas ton serveur.

Les cabinets (Michael Page, Hays, Robert Walters…) sont trouvés et testés par le Scout :
page exploitable et autorisée par `robots.txt` → source `page` (relue toutes les 12 h, **LLM rappelé seulement
si le contenu a changé**) ; sinon → requête `web_search` ou alerte e-mail recommandée.
Le Scout a pour consigne de ne jamais ajouter LinkedIn, Indeed ou Glassdoor comme page ; en plus, chaque page
est refusée si son `robots.txt` l'interdit.

Tu restes responsable de l'usage que tu en fais : vérifie les conditions d'utilisation des sites et API que tu
actives.

---

## Installation

Prérequis : Docker (Raspberry Pi 4/5, VPS ou poste) **ou** Python 3.12+.

```bash
git clone https://github.com/nioto22/jobradar.git && cd jobradar
cp .env.example .env && nano .env          # clés et réglages (voir ci-dessous)
mkdir -p data
docker compose up -d --build
docker compose logs -f
```

Sans Docker :
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m jobradar doctor                   # vérifie Claude, Telegram, API, IMAP
python -m jobradar run --dry-run            # un run complet, notifications affichées en console
```

### Avec un assistant de code (Claude Code ou équivalent)
Deux prompts, en anglais, guident l'assistant ; il te répond dans ta langue. Ouvre-le dans le dépôt cloné et demande :
1. `Read docs/prompts/install.md and follow it` : [installation](docs/prompts/install.md), tests et premier run de
   démonstration, sans clé et sans envoi.
2. `Read docs/prompts/configure.md and follow it` : [configuration](docs/prompts/configure.md) par une série de
   questions, puis brouillons des fichiers de `config/` et du `.env` à relire. Tu remplis toi-même les clés.

Une page de présentation en anglais se trouve dans [`docs/index.html`](docs/index.html).

### 1. Ton profil (indispensable)
1. `config/candidate.md` : remplace le modèle par ton profil (expérience, compétences, critères, prétentions,
   formulations à éviter). C'est ce que lit Claude pour noter les offres et rédiger les brouillons.
2. `config/profiles.yaml` : section `domain` (métier visé, guide de notation, compétences bonus, regex) et
   un bloc par profil de recherche (zone, télétravail, contrats, mots-clés par connecteur).
   **Si ton métier n'est pas développeur Android**, renseigne aussi la section `prefilter` et tous les champs
   de `domain` : leurs valeurs par défaut (dans le code) ciblent Android / Kotlin, et le pré-filtre écarterait
   sinon toutes tes offres avant l'analyse. `instances/exemple/config/profiles.yaml` montre une config complète.
3. `config/sources.yaml` : les sources seed et leurs requêtes (adapte les mots-clés de recherche web).
4. `config/scout.md` : pistes pour le Scout (cabinets, job boards, pages carrières de ton secteur).

Pour un métier très différent de l'exemple, pars de `instances/exemple/config/`.

### 2. Telegram (5 min)
1. Sur Telegram, `@BotFather` → `/newbot` → copie le token dans `TELEGRAM_BOT_TOKEN`.
2. Lance le conteneur une première fois, envoie `/start` à ton bot : il répond ton `chat_id` → `TELEGRAM_CHAT_ID`.
3. `docker compose up -d` (un simple `restart` ne relit pas `.env`) puis `docker compose exec jobradar python -m jobradar test-telegram`.

### 3. Clés d'API (toutes optionnelles, sauf Anthropic)
| Variable | Où | Coût |
|---|---|---|
| `ANTHROPIC_API_KEY` | console.anthropic.com | voir « Coûts » |
| `FRANCE_TRAVAIL_CLIENT_ID/SECRET` | francetravail.io → créer une application → API *Offres d'emploi v2* | gratuit |
| `ADZUNA_APP_ID/KEY` | developer.adzuna.com | gratuit |
| `SERPAPI_KEY` | serpapi.com | quota gratuit mensuel limité — la source est réglée à 1 passage/jour |
| `IMAP_*` | Gmail : activer IMAP + mot de passe d'application | gratuit |

Sans clé, le connecteur est simplement ignoré (statut `skipped`).

### 4. Alertes e-mail (recommandé : ta meilleure source LinkedIn)
Crée un libellé Gmail `JobAlerts` + un filtre qui y range les e-mails de `jobalerts-noreply@linkedin.com`,
`jobs.ch`, `jobup.ch`, `welcometothejungle`, `free-work`, `malt`, etc. Puis crée des alertes sur ces
plateformes avec tes mots-clés et tes zones, fréquence quotidienne.

Le Scout te proposera d'autres alertes dans son rapport hebdomadaire.

---

## Utilisation

**Telegram** : `/run [profil]` · `/scout` · `/top [profil]` · `/stats` · `/sources` · `/profils` · `/pause` · `/resume`.
Sur chaque offre : 👍 / 👎 (rappelés à Claude aux analyses suivantes), ✅ Postulé, ✍️ Brouillon (message de candidature + 3 questions à poser).

**CLI** :
```bash
python -m jobradar run --dry-run            # un run complet, notifications affichées en console
python -m jobradar run --profile geneve --no-scout --force
python -m jobradar scout                    # session de repérage de sources
python -m jobradar sources | stats | graph  # santé des sources, bilan, graphe Mermaid
python -m jobradar doctor                   # test de la configuration
python -m jobradar serve                    # bot + planification (commande du conteneur)
```

## Personnaliser
- `.env` : seuils (`NOTIFY_THRESHOLD`, `HOT_THRESHOLD`), plafond LLM par run, fréquence.
- Le dossier `config/` est monté en lecture seule dans le conteneur : modifie puis `docker compose restart`
  (pour `.env` : `docker compose up -d`).
- Le Scout ajoute ses sources en base, sans toucher `sources.yaml`.

## Plusieurs candidats : les instances

Le moteur (la chaîne et le Scout) est commun ; tout ce qui est propre à une personne vit dans un dossier d'instance :

```
config/ + data/ + .env              ← instance principale
instances/exemple/                  ← instance d'exemple (candidate fictive, supply chain)
├── config/profiles.yaml            ← métier visé (section `domain`), profils Lausanne / Lyon,
│                                     taux 80 %, plancher salarial, entreprise exclue, pré-filtre
├── config/sources.yaml             ← sources seed (pas de job boards remote)
├── config/candidate.md             ← profil lu par Claude (notation et brouillons)
├── config/scout.md                 ← pistes du Scout
├── .env                            ← à créer : bot Telegram + chat_id + libellé Gmail propres à l'instance
└── data/                           ← base SQLite séparée (créée au premier run)
```

- **Clés partagées** : les clés API absentes du `.env` de l'instance (Anthropic, Adzuna, France Travail,
  SerpAPI, IMAP_HOST/USER/PASSWORD) sont reprises du `.env` racine.
- **Clés jamais partagées** : `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` et `IMAP_FOLDER`. Une instance ne peut
  donc pas poster dans le Telegram d'une autre.
- **CLI** : ajoute `--instance exemple` (ou `-i exemple`) à n'importe quelle commande :
  `python -m jobradar -i exemple doctor`, `python -m jobradar -i exemple run --dry-run`.
- **Nouvelle instance** : copier `instances/exemple` sous un autre nom, adapter les 4 fichiers de `config/`,
  créer son `.env`, puis ajouter un service dans `docker-compose.yml` (un modèle commenté y figure).

Règles génériques pilotées par `profiles.yaml › domain` : compétences bonus (+4 chacune, 2 max),
taux d'activité visé (`work_rate_target`, bonus si compatible, pénalité si 100 % seulement),
plancher salarial par profil (`salary_floor`, pénalité si l'offre chiffrée est en dessous),
entreprises exclues (`exclude_companies`, ex. employeur actuel).

## Coûts estimés (Claude API)
- Étude : ~0,005 $ par annonce pertinente (Haiku) — seules les annonces qui passent le pré-filtre et jamais vues sont analysées.
- Recherche web : 6 requêtes/jour × ≤ 3 recherches (~0,01 $ l'unité) + extraction.
- Scout : 1 session/semaine (Sonnet), < 1 $.
- Ordre de grandeur avec la config d'exemple : **15–25 $/mois**, dont une bonne moitié pour les sources
  `web_search` (désactivables dans `sources.yaml`). `MAX_LLM_JOBS_PER_RUN` plafonne chaque run.
- Les autres API (France Travail, Adzuna, Remotive, Remote OK, Himalayas) sont gratuites ; SerpAPI a un quota gratuit.

## Sécurité et vie privée
- **Clés et mots de passe** : uniquement dans `.env` (et `instances/<nom>/.env`), ignorés par git.
  Seul `.env.example`, sans aucun secret, est versionné. Utilise un **mot de passe d'application** IMAP, jamais ton mot de passe principal.
- **Ne commite jamais `data/`** ni `instances/*/data/` : la base SQLite contient les annonces, leurs analyses et
  ton feedback (dont les offres où tu as postulé). Ils sont dans `.gitignore`.
- **`config/candidate.md` rempli = données personnelles.** Si tu forkes ce dépôt publiquement, garde ta
  config réelle hors du dépôt (ou dans un fork privé).
- `CONTACT_EMAIL` est envoyé dans le User-Agent à chaque site contacté : mets une adresse que tu acceptes de montrer.
- Les commandes et boutons du bot Telegram ne répondent qu'au `TELEGRAM_CHAT_ID` configuré ; seul `/start`
  répond à tout le monde (il affiche le `chat_id` de l'expéditeur et l'aide).

## Tests
```bash
pip install -r requirements-dev.txt
pytest -q
```
Connecteurs testés sur des réponses figées (`tests/fixtures`, données fictives), règles métier, déduplication,
notifications, instance d'exemple, et un test d'intégration du graphe complet avec un faux LLM (`tests/test_graph.py`).

## Structure
```
jobradar/
├── graph.py            # la chaîne LangGraph (StateGraph + Send)
├── agents/             # scout · collector · analyst · notifier · automation
├── connectors/         # outils de récupération (API, RSS, IMAP, pages, web_search)
├── telegram_bot.py     # runtime : commandes, feedback, planification
├── db.py · http.py · llm.py · models.py · config.py
config/                 # profils, sources, profil candidat (modèle)
instances/exemple/      # instance d'exemple fictive
docs/                   # page de présentation et prompts d'installation
tests/
```

## Bonnes pratiques intégrées
- **User-Agent** : `JobRadarBot/1.0 (personal job alerts; contact: <CONTACT_EMAIL>)` par défaut. Exception :
  l'API Remote OK et les flux RSS sont appelés avec un User-Agent de type navigateur (suffixé `JobRadarBot/1.0`).
- **robots.txt** respecté pour les pages de cabinets (connecteur `page`) et les tests de pages du Scout.
  Il n'est pas consulté pour les API ni les flux RSS. Si `robots.txt` est absent ou inaccessible
  (erreur réseau ou statut ≥ 400), la page est considérée comme autorisée.
- Délai minimal par domaine, retries avec backoff, quotas par source (`min_interval_hours`).
- Attribution Remote OK / Himalayas / Remotive dans les messages.
- E-mails lus en IMAP `readonly` avec `BODY.PEEK` : jamais marqués lus, jamais modifiés.

## Licence
[MIT](LICENSE).
