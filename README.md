# Localization QA

Find broken placeholders, plurals and terms in your translation files before they ship.

![Nine problems found in an invented Polish shop translation: a renamed placeholder, a label that is too long and a missing tag](docs/images/main.png)

## What it does

For developers and translators who ship software in languages that they cannot all read. It compares a translated file
with the original and lists what would break or look wrong.

| Finding | Severity |
|---|---|
| Missing, renamed or swapped placeholders, broken ICU message format, missing or extra tags | Error |
| Missing keys, empty translations, missing plural forms, broken characters | Error |
| A label over the length limit that you set, a forbidden translation of a term | Error |
| Different numbers, text that is still the source, unusual length, spaces at the ends, a glossary term that is missing, extra or repeated keys, fuzzy PO entries | Warning |
| Different punctuation at the end, a language without plural data | Note |

- Reads JSON resource files and gettext PO files.
- Takes a glossary (CSV) and length limits (JSON) if you have them.
- **Accept** a finding that is fine as it is. It stays hidden in later checks of the same language until the text changes.
- If you ask for it, an AI also reads the strings for wrong or missing meaning, grammar and tone.
- With the API it can stop a release: look at `counts.error`.

## How it works

```
translated file + original ──► pairs of strings ──► checks by rules ──► findings, errors first
     (PO files hold both)                                                  │
     glossary, length limits ─────────────────────────┘                   ▼ only if you ask
                                                        AI, up to 40 strings at a time ──► checked comments
```

Files are read in a background job, in a separate process with limits on time and memory.

## Where AI is used, and how it is checked

All findings in the table above come from rules, without AI.

The AI review gets the strings and the target language. For each comment it names the string, copies the words it means,
explains the problem in English and may suggest a text. Code then checks:

- A comment on a string that does not exist, or with words that are not in the translation, is dropped.
- A suggestion that loses a placeholder or a tag is dropped. The comment stays.
- Dropped comments are listed with the reason.

Whether a comment on meaning is right cannot be checked by code. Ask a speaker of the language before you act on it.
The review goes on where it stopped if your AI budget runs out.

## How good it is

`uv run pytest tests/unit/test_localization_qa.py -q` runs every rule on small invented strings. The bundled example is
an invented app in Russian with deliberate mistakes. It gives 11 findings, and each one points at a mistake that was put
there; a renamed placeholder counts as two, one missing and one unknown. The rules were written with such examples in
mind, so this does not show how many problems they miss, or how many false findings they give, in real files.

The answers of the live AI have not been tried or measured. The tests use prepared answers.

## Try it with the API

Create a key on the account page. Files are sent as text.

```sh
curl $APP/api/v1/localization-qa/checks -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "de.json", "lang": "de", "source": "{\"hi\": \"Hello {name}\"}", "target": "{\"hi\": \"Hallo {nmae}\"}"}'
curl $APP/api/v1/localization-qa/checks/$ID -H "Authorization: Bearer $KEY"
```

```json
{"id": "01a2a697-b7ee-739b-941d-10cc07e6dfb6", "name": "de.json", "status": "working", …}
{"id": "01a2a697-b7ee-739b-941d-10cc07e6dfb6", "status": "ready", "strings": 1, "counts": {"error": 2, "warning": 0, "info": 0}, …}
```

```sh
curl "$APP/api/v1/localization-qa/checks/$ID/findings?severity=error" -H "Authorization: Bearer $KEY"
```

```json
[{"position": 1, "rule": "placeholder", "key": "hi", "message": "Missing placeholder: {name}.", …},
 {"position": 2, "rule": "placeholder", "key": "hi", "message": "Unknown placeholder: {nmae}.", …}]
```

## Limits

- **Size:** 20,000 strings in a file and 20,000 characters in a string. One request can be 5 MB in all, both files
  together. The 2,000 most severe findings are kept, and the page says how many were left out.
- **Formats:** JSON (nested or flat, with i18next plural keys such as `items_one`) and PO. Not XLIFF, Android XML, iOS
  strings, ARB or YAML.
- **Placeholders:** `{name}`, `{{name}}`, `${name}`, `{total, number}`, `%s`, `%1$s`, `%(name)s` and `$t(key)`.
- **ICU plural and select messages:** arguments and branches are compared. Tags and a missing `#` inside the branches
  are not.
- **Tags** are counted. Changed attributes, such as another link address, and a wrong order are not found.
- **Plural forms** are known for 32 languages, entered by hand from the Unicode CLDR rules: Arabic, Bengali, Chinese,
  Croatian, Czech, Danish, Dutch, English, Finnish, French, German, Greek, Hebrew, Hindi, Hungarian, Indonesian, Italian,
  Japanese, Korean, Norwegian, Polish, Portuguese, Romanian, Russian, Slovak, Slovenian, Spanish, Swedish, Thai, Turkish,
  Ukrainian and Vietnamese. For others a note says that they were not checked. Ordinal forms (1st, 2nd) are not checked.
- **Length** warnings come from a rule of thumb. Set limits for labels where the space is fixed.
- **Glossary:** endings of words are allowed for Latin, Greek and Cyrillic letters, by a simple rule that can miss
  irregular forms. In other scripts the term must appear exactly.

## Data and privacy

- **Stored:** the texts of the files, the findings, and the email address of whoever made the check (or "api key").
  They stay until somebody deletes the check.
- **Who sees it:** every member of your organization, and programs with its API keys. Every member can accept findings
  and delete checks.
- **Sent to Anthropic:** nothing, unless you ask for the AI review. Then the keys, sources and translations of all
  translated strings are sent.
- **Deleting a check** removes its files and findings. What was accepted stays, so that it stays hidden in later checks:
  the key, the rule, a fingerprint of the text and who accepted it. Daily backups keep a copy for 14 days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/localization_qa/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
