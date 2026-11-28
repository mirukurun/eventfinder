# eventfinder

**Website:** [mirukurun.github.io/eventfinder](https://mirukurun.github.io/eventfinder/)

Finds **in-person events across Europe that match your interests** and sends them to
you: first a full **look 2–3 months ahead**, then **only what's new**. You pick
the cities and the topics; the sources for each country come with it. No paid
APIs, no server. It runs on your machine (or GitHub Actions) and writes the
digest as Markdown, a calendar (`.ics`) and JSON. Want it in a messenger? Build
a small local plugin: [docs/telegram-bot.md](docs/telegram-bot.md) shows how,
step by step.

It is built to be **set up and run by an AI agent** (Claude Code, Codex, Cursor, ...):
open the repo in one and say *"set this up for me"*. The agent follows
[`AGENTS.md`](AGENTS.md). Doing it by hand takes about five minutes too.

```
collect (14 channels) → place in your cities → dedupe → filter → read each event page
→ score against your interests → drop sold-out / closed → first look or "new only" → deliver
```

## Channels

| Collector | What it reads | Needs |
|---|---|---|
| `luma` | lu.ma discovery around each city's coordinates (hundreds of events per big city) + community calendars | – |
| `meetup` | Meetup in-person search, walked in date windows across the whole horizon, keyword searches, groups | – |
| `eventbrite` | Eventbrite city listings for your spheres' categories + free events | – |
| `allevents` | allevents.in city/category pages | – |
| `foundercal` | foundercal.com curated startup/tech events (≈20 European cities) | – |
| `bevy` | Google Developer Groups, Friends of Figma, Startup Grind, CNCF, UiPath (Bevy API), filtered to your cities | – |
| `confs_tech` | confs.tech open conference data (ux, product, data, devops, ...) | – |
| `web_search` | **search engine** queries built from your cities × topics, plus **LinkedIn events** (`site:linkedin.com/events`) | a search API key ¹ |
| `linkedevents` | open city event APIs (Helsinki and others) | – |
| `opendatasoft` | city open-data portals (e.g. *Que faire à Paris*) | – |
| `wp_events` | WordPress sites running *The Events Calendar* (venues, coworkings, chambers) | – |
| `linked_pages` / `jsonld_pages` | any site with schema.org event data | – |
| `ics` | any iCalendar feed | – |
| `event_urls` | single hand-picked events (also what agents add) | – |

¹ Brave Search (free tier), Google Programmable Search (100/day free), serper.dev or your own
SearXNG. Set one in `.env`. LinkedIn shows event pages only to logged-in users, so
LinkedIn events are built from the search result (title + date in the snippet), and you
open them in your own logged-in browser. Nothing logs in to LinkedIn for you.
Without a key, an AI agent can run the same searches with its own web search
(`run.py queries` → `run.py add`).

Every collector fails soft: one broken site never stops the run.

## Setup

```bash
git clone <this repo> eventfinder && cd eventfinder
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml      # edit: locations + spheres
cp .env.example .env                    # optional: search key, plugin secrets
.venv/bin/python run.py doctor          # what your config resolves to
.venv/bin/python run.py --dry-run       # try it: prints, sends and remembers nothing
.venv/bin/python run.py                 # the real thing
```

### config.yaml in 20 seconds

```yaml
locations:
  - { city: Berlin, country: DE }
  - { city: Lisbon, country: PT }
interests:
  spheres: [ai, design, startup]   # python run.py spheres
filters:
  horizon_days: 90
  currency: EUR
  max_price: 30
```

That's it. Coordinates, time zone, currency, local languages and the city's own
sources come from [`sources/countries/`](sources/countries). Everything else is
optional and documented inline in [`config.example.yaml`](config.example.yaml):
your own keyword profile, extra sources, disabling channels, companies to watch,
delivery.

**Spheres**: `ai`, `tech`, `data`, `design`, `marketing`, `startup`, `business`,
`finance`, `sustainability`, `science`, `culture`, `careers`. Each decides what
is searched on every platform *and* how events are scored. Add your own keywords
with a profile (`profile/example_interests.yaml`). An agent can build one from your
CV.

## How runs work

* **First look:** the first run for a city sends every on-profile event in the
  horizon (default 90 days): ⭐ top picks, then the rest by week and month.
  Adding a city later gives that city its own first look.
* **Updates:** every later run sends only events it hasn't delivered before,
  grouped by topic. Nothing new means no message.
* **Repeats:** a weekly meetup shows up once ("🔁 +5 more dates"), not every week.
* **Can you get in?** Each candidate's page is read (cached for 3 days): full
  description, real price, in person or online, and registration state. Sold-out,
  waitlist-only, closed and cancelled events are dropped.
* **Files** (`output/`): `latest.md` (this run), `upcoming.md`, `events.ics`
  (import or subscribe), `events.json` (all delivered, still-upcoming events).
* **Sending it somewhere** (Telegram, Slack, e-mail, ...): your own plugin in
  `plugins/` (gitignored), one `deliver()` function. See
  [plugins/README.md](plugins/README.md) and the Telegram walkthrough in
  [docs/telegram-bot.md](docs/telegram-bot.md).

```bash
run.py --first-look      # full overview again, for every city
run.py reset Berlin      # first look again for one city, next run
run.py --all --dry-run   # everything on-profile, including what was sent
run.py --only luma meetup --no-verify   # quick partial run
```

## Adding sources

```bash
run.py probe https://some-venue.example/events    # which collector fits + config snippet
run.py add   https://luma.com/abc123              # one event → my_sources.yaml
run.py add   https://www.meetup.com/some-group/ --location Berlin
run.py sources                                    # everything that runs, per city
```

Your own sources go in `config.yaml` → `sources.add`, or in `my_sources.yaml` via
`run.py add`. Sources useful to everyone in a city belong in the registry:
see [CONTRIBUTING.md](CONTRIBUTING.md). PRs adding local calendars are the most
valuable contribution.

## Scheduling

* **macOS:** `./scripts/install_launchd.sh` (daily 08:00; `HOUR=7 MINUTE=30` to change)
* **Linux / cron:** `0 8 * * * cd /path/to/eventfinder && .venv/bin/python run.py >> logs/run.log 2>&1`
* **GitHub Actions:** [`examples/github-actions.yml`](examples/github-actions.yml) (private fork)

## Privacy

Everything personal stays on your machine and is gitignored: `config.yaml`,
`.env`, `my_sources.yaml`, `profile/*` and `plugins/*` (except the examples / README),
`cv/`, `data/`, `output/`, `logs/`. The finder only *reads* public pages and the APIs you give
it keys for.

## License

MIT, see [LICENSE](LICENSE). Respect each source's terms of use and rate limits.
The defaults are deliberately gentle.
