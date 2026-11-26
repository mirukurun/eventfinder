# Get the digest in Telegram (build your own bot)

The finder doesn't ship a messenger integration: it writes the digest to
`output/`, and anything that *sends* it lives in your own local plugin
(`plugins/`, gitignored, see [plugins/README.md](../plugins/README.md)). This guide
walks you, or your AI agent, through building one for Telegram. It takes about
15 minutes.

## 1. Create the bot (2 min)

1. In Telegram, open **@BotFather** → `/newbot` → choose a name and a username
   ending in `bot`.
2. BotFather replies with a **token** like `123456789:AA…`. Treat it like a password.
3. Open your new bot and press **Start** (a bot can't message you first).

## 2. Find your chat id

* Easiest: message **@userinfobot** and it replies with your numeric id.
* Or, after pressing Start in your bot, open
  `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and read
  `result[0].message.chat.id`.
* For a group: add the bot to the group, send a message there, use `getUpdates`
  (group ids are negative).

## 3. Put both in `.env`

```
TELEGRAM_BOT_TOKEN=123456789:AA…
TELEGRAM_CHAT_ID=123456789
```

`.env` is gitignored and loaded automatically. Check the bot works:

```bash
curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/sendMessage" \
  -d chat_id="$TELEGRAM_CHAT_ID" -d text="hello from eventfinder"
```

## 4. Write the plugin: `plugins/telegram.py`

What it has to do (the plugin contract is in [plugins/README.md](../plugins/README.md)):

1. **`deliver(ctx, digest, *, dry_run)`**: read the token and chat id from
   `os.environ`. If either is missing, log it and return `None`.
2. **Nothing new** (`digest.events` is empty): return `None`, unless you want a
   "nothing new today" message (the config has `updates.send_empty` for that).
3. **Format** each event in a few lines: title (bold), `when(ev, ctx)` · `price_label`
   · venue, then `access(ev)` and the organizer, then a link to `ev.url`. Put each
   section's `heading` above its events and `digest.title` / `subtitle` on top.
   Helpers: `eventfinder.delivery.digest.when` and `access`.
4. Use **`parse_mode: "HTML"`** and escape every text you insert
   (`html.escape`); only `<b>`, `<i>`, `<a href>` are needed. Set
   `disable_web_page_preview: true`, or every message unfurls the first link.
5. **Split** into messages under ~3,800 characters (Telegram's hard limit is 4,096).
   Break between events, never inside one, and repeat a section heading with
   "(cont.)" when a section continues in the next message.
6. **Send** with `POST https://api.telegram.org/bot<TOKEN>/sendMessage`
   (`chat_id`, `text`, `parse_mode`), about 0.4 s apart (rate limits). A response
   is fine when it's HTTP 200 and `"ok": true`.
7. **Return `True` only if every message went out**, otherwise `False`, so nothing is
   marked as sent and the next run tries again.
8. **`dry_run`**: build the messages, log how many, send nothing, return `None`.

Using an AI agent? Give it this file and say:

> Build `plugins/telegram.py` following docs/telegram-bot.md and plugins/README.md.
> Use httpx (already a dependency). Test it with `python run.py --dry-run`, then
> send one real message with `python run.py --limit 3 --no-mark`.

## 5. Check and run

```bash
.venv/bin/python run.py doctor               # "plugins: telegram"
.venv/bin/python run.py --dry-run            # builds the messages, sends nothing
.venv/bin/python run.py --limit 3 --no-mark  # one real test message, nothing remembered
.venv/bin/python run.py                      # the real run
```

To switch it off without deleting it: `delivery: { telegram: { enabled: false } }`
in `config.yaml`.

## Running in GitHub Actions

Plugins are gitignored, so a fork doesn't carry yours. In a **private** fork,
remove `plugins/*` from `.gitignore` and commit your plugin, then add
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` as repository secrets and pass them
as `env:` to the `run.py` step (see [examples/github-actions.yml](../examples/github-actions.yml)).

The same recipe works for Slack (incoming webhook), Discord (webhook), e-mail
(`smtplib`), ntfy.sh, Matrix and others: one `deliver()` and a secret in `.env`.
