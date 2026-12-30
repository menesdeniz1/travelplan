# TravelPlan

Self-hosted route and fare search for trips within Europe and Turkey. Besides direct flights, it looks for chains that fly to a nearby airport and continue by train or bus (for example Athens to Bratislava by plane, then on to Prague by train), compares them by total cost, travel time and connection risk, and can watch a trip and send a Telegram alert when the price falls within your budget.

It is a personal, single-user tool with a Turkish web interface and Telegram bot. It does not sell tickets or take payments; it links to Google Flights and to operator websites.

![Three result cards for London to Vienna: the cheapest flies to Bratislava and continues by bus, next to the best direct and the fastest option](docs/images/results.png)

*London to Vienna, replayed from a search recorded for the tests. Here, flying to Bratislava and taking a bus costs less than the direct flight. Prices are in Turkish lira; `~` marks estimates.*

## Features

- Direct, connecting, separate-ticket and flight plus train or bus options, with up to three automatic stops or your own ordered stops
- Arrive-by and depart-after rules, flexible dates, return trips, minimum stay at a stop, single-entry Schengen rule
- Cost breakdown covering tickets, baggage, airport transfers and overnight hotel; estimates are marked and unknown prices stay unknown
- Tour explorer that compares intermediate cities for a stopover
- Price watches with separate budgets for direct and side routes, background rescans and Telegram commands
- Web UI, REST API and local SQLite storage

## Quick start

CI uses Python 3.12 on Ubuntu and Windows; other versions are not covered by CI.

```bash
pip install -r requirements.txt
playwright install chromium   # needed for live Google Flights search
python server_v2.py
```

Open http://localhost:8085. The server listens on `127.0.0.1` by default. Settings are environment variables or a `.env` file; see `.env.example`.

For Telegram alerts, create a bot with BotFather and enter the token and chat ID in the web UI, or set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. For start-up at login on Windows or macOS, see [scripts/README.md](scripts/README.md).

## How it works

- `travel_engine/route_engine/`: resolves places to airports, spends a fixed budget of live flight searches across categories (direct, nearby airports, low-cost hubs), skips searches that calendar prices rule out, and builds chains best-first over time-stamped legs. Times are computed in UTC, and each leg keeps its IANA time zone.
- `travel_engine/providers/`: one module per data source behind shared interfaces; Google pages are read with Playwright.
- `server_v2.py`: threaded HTTP server for the UI (`static/`) and REST API, the background watch scanner and the Telegram bot.
- `tests/`: unit and integration tests with stubbed providers, captured fixtures and recorded routes replayed offline.

More detail (in Turkish): the [user guide](docs/KULLANIM.md) covers route rules, Telegram commands, environment variables, data retention and the REST API; [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the code. Current plan and open work: [docs/ROADMAP_V3.md](docs/ROADMAP_V3.md).

## Data sources

| Data | Source | Access |
| --- | --- | --- |
| Flights | Google Flights | page reading |
| Trains and buses | RegioJet, FlixBus, Trenitalia | undocumented endpoints |
| Bus price hints, Turkey to Greece or Bulgaria timetables | obilet | page reading |
| Fallback timetables | Google Maps | page reading |
| Hotel prices (opt-in) | Google Hotels | page reading |
| Public transport timetables (opt-in) | Transitous | open API; notify the project before enabling |
| Exchange rates | Frankfurter (ECB), open.er-api.com | public APIs |
| Airports | OurAirports | public-domain data included in the repository |

This tool is for personal, non-commercial use, and you are responsible for complying with the terms of use of every source it contacts.

## Limits

- Flight prices come from reading Google Flights pages, not from an official API, and there is no second flight source: a page change or a block can leave a search empty or partial. The train and bus sources can change or block access in the same way.
- Prices are for one adult. Baggage, transfer and hotel costs are rough estimates, and obilet timetables are not date-specific, so check before booking.
- There is no authentication. Run it on your own computer or a trusted home network, never on the internet.
- The buy-or-wait hint currently finds price history only when places are entered as airport codes (for example `ATH`, `PRG`).

## Tests

```bash
pip install -r requirements.txt
python -m pytest -q
ruff check .
```

The tests do not use the network. The browser smoke test needs Chromium (`python -m playwright install chromium`) and the front-end tests need Node.js; each is skipped when its tool is missing. CI runs lint and tests, with a coverage threshold on Ubuntu.

## Authorship and license

Mücahid Enes Deniz set the scope and roadmap (`docs/ROADMAP_V2.md`, `docs/ROADMAP_V3.md`) and merged the work. AI coding agents (Claude Code) wrote the code from task cards; every non-merge commit is authored or co-authored by Claude. Licence: MIT.
