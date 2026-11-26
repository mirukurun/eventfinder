# AGENTS.md: instructions for AI agents

You are helping a person set up and run **eventfinder** for themselves. The
repository is shared as-is; **everything personal is created on the user's side**
and is gitignored (`config.yaml`, `.env`, `my_sources.yaml`, `profile/*`,
`plugins/*`, `cv/`, `data/`, `output/`). Never commit those files or paste their contents anywhere
public.

Commands below are run from the repo root with the project's Python:
`.venv/bin/python run.py …` (create the venv first: `python3 -m venv .venv &&
.venv/bin/pip install -r requirements.txt`).

## 1. Set up (first conversation)

Ask, briefly, only what you can't infer:

1. **Cities**: one or more, anywhere in Europe. Check `run.py locations [CC]`.
   Cities in the registry need just `city` + `country`. For others, find
   lat/lon yourself and add them (plus `aliases` for local spellings).
2. **Topics**: map what they say to spheres (`run.py spheres`): `ai`, `tech`,
   `data`, `design`, `marketing`, `startup`, `business`, `finance`,
   `sustainability`, `science`, `culture`, `careers`. If they share a CV,
   LinkedIn summary or a description of their work, also write
   `profile/my_interests.yaml` (format: `profile/example_interests.yaml`): their
   job titles, tools and topics as strong keywords (weight 3.5–4, `topic:` = a
   sphere id), adjacent things at 1.5, things they explicitly don't want as
   negative. Set `interests.profile: profile/my_interests.yaml`.
3. **Constraints**: max price and currency (default 30 EUR), languages,
   in-person only (default yes), how far ahead (default 90 days).
4. **Delivery**: the finder writes `output/` (Markdown, `.ics`, JSON). If they
   want it sent somewhere (Telegram, Slack, e-mail, ...), build them a local
   plugin in `plugins/` following `plugins/README.md`. For Telegram, follow
   `docs/telegram-bot.md` step by step. Plugins are personal and gitignored:
   never add one to the shared repository. The user puts tokens in `.env`
   themselves. Don't ask them to paste secrets into the chat if they can edit
   the file directly.
5. **Web search / LinkedIn** (optional): a Brave Search API key (free tier) or
   Google Programmable Search key, or a SearXNG URL in `.env`. Without one, you can be
   the search engine (section 3).

Then:

```bash
cp config.example.yaml config.yaml      # edit locations, interests, filters, delivery
cp .env.example .env                    # the user fills in tokens
.venv/bin/python run.py doctor          # verify: locations resolved, collectors, keys
.venv/bin/python run.py --dry-run       # show the user the first look; adjust and repeat
```

Tune with the user after the dry run: too much noise → raise
`interests.min_score` or add negative keywords; too little → lower it, add
spheres, or add sources (section 2). `--min-score N` tries a value for one run.

When they're happy: `run.py` (the first real run sends the full overview and
remembers it), then schedule it (`scripts/install_launchd.sh` on macOS, cron, or
`examples/github-actions.yml`). Ask before installing anything that runs on a
schedule.

## 2. Find local sources for their cities

The platforms (lu.ma, Meetup, Eventbrite, ...) cover a lot, but every city has
calendars they miss: university and library lecture series, chambers of
commerce, coworkings and startup hubs, city open-data portals, venues,
professional associations, community groups. Finding them is where you add the
most value.

1. Search the web for e.g. `<city> <topic> meetup calendar`, `<city> startup
   events`, `<city> open data events API`, `<university> public lectures`,
   `<city> chamber of commerce events`, `<city> coworking events`, in English
   and the local language.
2. For each promising page: `run.py probe <url>`. It reports which collector can
   read it (`ics`, `wp_events`, `bevy`, `jsonld_pages`, `linked_pages`, lu.ma
   calendar, Meetup group) and prints the config snippet.
3. Add it: `run.py add <url> --as <collector> --location <city>` (writes
   `my_sources.yaml`), or put the snippet under `sources.add` in `config.yaml`.
4. `run.py --dry-run --only <collector>` to check that it yields events.
5. If a source would help **everyone** in that city, offer to contribute it to
   `sources/countries/<CC>.yaml` as a pull request (see CONTRIBUTING.md). Only with
   the user's OK, and never with personal data.

Pages with no machine-readable events can't be followed automatically. Tell the
user, and add individual events as in section 3.

## 3. Be the search engine (no search API key)

You can run the searches with your own web-search tool:

```bash
.venv/bin/python run.py queries --json     # today's queries (location + query); --all for every one
```

For each query, search. For each result that is a **specific upcoming event** in
one of their cities:

* `run.py add <url> --location <city>`. Pages with schema.org data (most event
  platforms) are read automatically.
* LinkedIn events and other pages that need a login: add title and date from
  what you saw: `run.py add <url> --title "…" --date "2026-12-09 18:00" --location <city>`.
* A listing page or calendar with many events: `run.py probe <url>` and add it as a
  source rather than event by event.

Then run `run.py` as usual: added events go through the same filters, scoring and
"already sent" logic, so adding something twice or adding something off-topic is
harmless.

## 4. Running it day to day

* `run.py` sends only new events. When the user adds a city, that city gets its own
  first look on the next run. `run.py reset <city>` repeats one.
* Outputs for you to read and summarise: `output/latest.md` (this run),
  `output/upcoming.md` and `output/events.json` (every delivered upcoming event).
* Logs: `logs/run.log` when scheduled. Collectors fail soft and log a warning: a
  `404` usually means a group or calendar was renamed. Fix the slug in the config, or
  in the registry via PR.

## Rules

* Read-only on the web: collectors fetch public pages and documented APIs.
  Don't add code that logs in to sites (LinkedIn, Facebook, ...), bypasses
  captchas or bot protection, or ignores rate limits. Keep the gentle defaults
  (`workers`, `max_pages`).
* Don't put a user's personal data (name, CV content, chat id, tokens) into any
  tracked file, issue or PR.
* Changes useful to everyone (a new country, a city's sources, a new collector,
  a better sphere) are welcome upstream; personal tuning stays in their config.

## Code map

```
run.py                      entry → eventfinder/cli.py (commands)
eventfinder/config.py       config.yaml → Context (locations, spheres, sources per collector)
eventfinder/registry.py     sources/countries/*.yaml, sources/platforms.yaml, spheres/*.yaml
eventfinder/pipeline.py     collect → locate → dedupe → filter → details → score → verify
eventfinder/collectors/     one module per channel; subclass Collector, @register, add to COLLECTORS in config.py
eventfinder/details.py      reads an event's own page (lu.ma / Meetup / schema.org), cached
eventfinder/score.py        keyword relevance
eventfinder/store.py        SQLite state: sent events, first look per location, page cache
eventfinder/delivery/       digest.py (sections) → files.py; plugins.py loads the user's plugins/*.py
```
