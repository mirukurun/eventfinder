# Contributing

The most valuable contributions are **local sources**: the calendars of a city
that the big platforms miss. A single YAML entry helps everyone who lives there.

## Add a source for a city

1. Check it can be read: `python run.py probe <url>`. It tells you the collector
   and prints the entry.
2. Add it under the city in `sources/countries/<CC>.yaml`:

   ```yaml
   cities:
     - name: Berlin
       lat: 52.52
       lon: 13.405
       sources:
         - collector: wp_events
           name: "Some coworking"
           url: "https://coworking.example"
           spheres: [startup, business]   # only users who picked one of these get it
           boost: 1.0                     # optional: on-topic by construction
   ```

   A source for the whole country goes in the top-level `sources:` (optionally
   limited with `cities: [Berlin, Hamburg]`).
3. Test it with a config that uses that city:
   `python run.py --dry-run --only <collector>`.
4. Open a pull request. Say what the source is and roughly how many relevant events
   it has per month.

Guidelines: public pages only (no logins); prefer structured feeds (ICS, APIs,
schema.org) over HTML scraping; tag `spheres:` so people only get what they
care about; no personal or members-only calendars.

## Add a country or city

Copy an existing `sources/countries/<CC>.yaml`. Required per city: `name`,
`lat`, `lon`. Add `aliases` (local spellings, suburbs) and `local_name` where the
platforms use the local name (Meetup's `location=de--München`). Set `meetup`,
`eventbrite`, `allevents`, `foundercal` only when the derived slug is wrong.

## Improve a sphere

`spheres/<id>.yaml` holds the keywords (scoring) and the per-platform search
terms. Good keywords are specific phrases ("design systems", not "design");
broad words go in a low-weight group. Local-language keywords are very welcome.

## Add a collector

A module in `eventfinder/collectors/`: subclass `Collector`, set `name`, implement
`collect()` returning `Event`s (set `ev.location` to a `Location.id`; give prices
as `raw_price=(amount, currency)`), decorate with `@register`, import it in
`collectors/__init__.py` and add the name to `COLLECTORS` in `config.py` (and
to `PLATFORM_COLLECTORS` if it runs for every location). Document its config
entry in the class docstring, add defaults to `sources/platforms.yaml`, and
teach `run.py probe` to recognise it if it reads a kind of site.

Be gentle: few workers, a retry at most, honour 429s, and fail soft (log and
return what you have).
