# plugins/ — your own delivery (local, gitignored)

The finder itself only writes files to `output/` (`latest.md`, `upcoming.md`,
`events.ics`, `events.json`). To have the digest **sent** somewhere (a Telegram or
Slack bot, e-mail, Notion, a webhook), drop a module here. Everything in this
folder except this README is gitignored: your plugin, its tokens and its quirks
stay on your machine.

A plugin is `plugins/<name>.py` with one function:

```python
def deliver(ctx, digest, *, dry_run: bool) -> bool | None:
    """True = delivered, False = failed (nothing is marked as sent, the next run
    retries), None = not configured / nothing to do."""
```

* `digest.title`, `digest.subtitle`, `digest.sections` (each: `heading`, `events`,
  `level` 1 = a city's first-look part, 2 = a section), `digest.events` = all events.
* Each event: `title`, `url`, `start`, `venue`, `price_label`, `organizer`, `topic`,
  `matched_keywords`, `availability`, `location` (→ `ctx.location(id).city`).
* Ready-made helpers: `eventfinder.delivery.digest.when(ev, ctx)` (local date/time),
  `access(ev)` (registration state), `eventfinder.delivery.files.render_markdown(ctx, digest)`.
* Secrets go in `.env` (loaded automatically, read with `os.environ`); options in
  `config.yaml` under `delivery.<name>:`. `delivery.<name>.enabled: false` turns a plugin off.
* With `dry_run`, print or log what you would send, and send nothing.

`python run.py doctor` lists the plugins it found. Step-by-step example:
[docs/telegram-bot.md](../docs/telegram-bot.md).
