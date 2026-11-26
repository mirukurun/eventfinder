"""Local delivery plugins.

The core only writes files (output/). Anything that *sends* the digest
somewhere - a chat bot, e-mail, Slack, Notion, a webhook - is a plugin you
write for yourself and keep locally in `plugins/` (gitignored). See
plugins/README.md and docs/telegram-bot.md for a worked example.

A plugin is a module `plugins/<name>.py` with one function:

    def deliver(ctx, digest, *, dry_run: bool) -> bool | None:
        ...

  ctx      eventfinder.config.Context - `ctx.get("delivery.<name>.…")` reads
           your config, `ctx.location(ev.location)` the event's city
  digest   eventfinder.delivery.digest.Digest - title, subtitle, sections
           (heading, events, level); `digest.events` is every event in it
  dry_run  True: show what you would send (print), send nothing

  return   True  = delivered    (events get marked as sent)
           False = tried and failed (nothing is marked; the next run retries)
           None  = not configured / nothing to do (ignored)

A plugin runs unless `delivery.<name>.enabled: false` in config.yaml.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from ..log import get_logger
from ..registry import ROOT

log = get_logger("delivery.plugins")

PLUGINS_DIR = ROOT / "plugins"


def discover() -> dict[str, ModuleType]:
    out: dict[str, ModuleType] = {}
    if not PLUGINS_DIR.is_dir():
        return out
    for path in sorted(PLUGINS_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        name = path.stem
        try:
            spec = importlib.util.spec_from_file_location(f"eventfinder_plugin_{name}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001 - a broken plugin must not stop the run
            log.error("plugin %s failed to load: %s: %s", path.name, type(exc).__name__, exc)
            continue
        if not callable(getattr(mod, "deliver", None)):
            log.warning("plugin %s has no deliver(ctx, digest, *, dry_run) - skipped", path.name)
            continue
        out[name] = mod
    return out


def enabled(ctx) -> dict[str, ModuleType]:
    return {n: m for n, m in discover().items() if (ctx.get(f"delivery.{n}") or {}).get("enabled", True) is not False}


def deliver_all(ctx, digest, *, dry_run: bool) -> dict[str, bool | None]:
    """Run every enabled plugin; {name: result}."""
    results: dict[str, bool | None] = {}
    for name, mod in enabled(ctx).items():
        try:
            results[name] = mod.deliver(ctx, digest, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            log.error("plugin %s failed: %s: %s", name, type(exc).__name__, exc)
            results[name] = False
        log.info("plugin %s -> %s", name, {True: "delivered", False: "FAILED", None: "skipped"}.get(results[name], results[name]))
    return results
