# D2 Trader

Tracks Diablo II: Resurrected item prices per market, establishes a fair price range,
and tells you when something you watch reaches your price. Everything is built around
ladder resets, which move prices more than anything else in the game.

Generated from [devkit](https://github.com/alexandrec90/devkit)'s project
template. The agent harness in `scripts/hooks/` is vendored from there — see
`CLAUDE.md`, "Vendored agent harness".

## Quick start

```bash
cp .env.example .env          # then set COMPOSE_PROJECT_NAME and anything else you want
docker compose up -d --build  # database, migrations, dashboard, collector
```

Then open <http://127.0.0.1:8010>. The first catalog sync takes about six minutes,
because diablo2.io is fetched at one page a minute; until it finishes, no item can be
added to a watchlist. `/sources` shows what each collector is doing.

Port 8010 is held by devkit's dashboard gateway (`devkit.dashboards`, `scripts/dashboards.py`
in devkit). The first request starts `app`, and `app` is stopped again after 30 minutes
without a request, so the dashboard holds memory only while it is in use. The container
itself publishes on 18010 (`APP_BACKEND_PORT`). Without the gateway running, 18010 is the
dashboard's address.

A merge then deploys itself: once this checkout fast-forwards, the dashboard and the
worker each restart onto the new code (the worker after the job in hand), installing
changed dependencies and applying migrations first. Only the main checkout, on `main`, does
this. A change to `docker-compose.yml`, the `Dockerfile` or `.env` still needs the command
above; `d2_trader/release.py` says how the rest works.

For development:

```bash
uv sync --all-extras          # creates .venv from the committed uv.lock
docker compose up -d db
pytest                        # applies migrations itself
python scripts/e2e.py         # do the parsers still understand the live sites? (diablo2.io)
python scripts/e2e.py --ci    # the same for the sites CI's E2E job fetches (Blizzard)
python -m d2_trader run seasons   # one collection job, now
```

## Data sources

Read this before changing what the collectors do. Each source's rules were checked on
2026-11-06, and they differ.

| Source | What it gives | How it is reached |
| --- | --- | --- |
| Blizzard news | The official season schedule | Automatic, every 6 hours |
| diablo2.io | Item catalog; a second opinion on season dates (its sales are not collected) | Automatic, weekly, inside its robots.txt, one page a minute |
| Traderie | Live asks, bids and completed trades, per market | Automatic, every 30 minutes, when `TRADERIE_ENABLED=true` |
| d2jsp | Forum gold prices | **Not collected** |
| d2runewizard.com | The online terror zone, now and next | Automatic, every 15 minutes, through its open API |

**Traderie is on, by the operator's decision.** Its
[Terms of Service](https://traderie.com/termsofservice), section 4, say you agree not to
"use any robot, spider, or other automatic device, process, or means to access the
website for any purpose, including monitoring or copying any of the material". The
operator turned collection on anyway on 2026-11-07, for personal, non-commercial use,
accepting the risk: an IP block or action on the Traderie account. It is off in code
(`config.py`), so a fresh clone sends nothing until `.env` says so. Its API is
undocumented, and could change without notice.

**d2jsp is never fetched.** Its [rules](https://forums.d2jsp.org/info.php?p=9) say "No
botting or automation of any features within d2jsp", including page refreshing, and its
forums sit behind a bot challenge. The dashboard had an Import page for pasting its
prices by hand; it went unused and was removed on 2026-12-02.

**Terror zones come from d2runewizard.com**, checked 2026-11-30. Its tracker API is
offered for integrations ([fair use](https://d2runewizard.com/integration)): link back
to the tracker wherever the data shows (the footer does), poll no faster than its cache,
keep the data in this app. Its zones are player reports, so a wrong or late "next" is
possible. A zone ticked on the **Terror zones** page sends a notification when it is next
or up, its times on US Eastern time (EST, or EDT in summer). Two
alternatives were ruled out. d2emu.com's Terms forbid scraping and API use without
permission, and its page encodes zone names against bots. And the rotation computed from
the game's `desecratedzones.json` is the offline plan: online servers use another seed,
and it disagreed with Battle.net on the day it was checked.

**A site that refuses this app is left alone.** `d2_trader/sources/http.py` is the only
HTTP path. It honours robots.txt, identifies itself honestly, and waits a random gap
between requests: the site's minimum stretched by 0-100% (`PACE_JITTER`), with each poll
taking its items in a fresh order. That spreads the load; it is not a disguise. It stops
on a 403 or a challenge page, with no retries, and a blocked job waits four times its
interval. Do not add a browser user agent, a proxy or a challenge solver: a refusal is an
answer.

## Only Traderie's prices are shown

Every price on the dashboard, and every price an alert judges, is a Traderie listing
(`_listings` in `services/pricing.py`, `active_asks` in `services/rune_values.py`).
diablo2.io's sales are not collected (the job was removed on 2026-12-02; rows it stored
earlier stay in `listings`, unread), and forum gold (d2jsp's currency)
appears nowhere on the dashboard: no rate section, no rate row, no rule currency. The
code that measured fg through runes (`forum_gold.py`, `services/fg_rates.py`) remains,
with no prices left to feed it.

## Live pages

Every page checks for new data every 15 seconds and redraws itself when anything it shows
has changed, and every 5 minutes anyway so countdowns move. It holds off while you are
typing in a form, have a panel open, or are hovering over a chart. The header says
"Live", or why it is waiting.

The dashboard's footer credits diablo2.io, as the site asks of users of its public API.
That request was made for the API, and this app does not use it, but it costs nothing.

## How resets are handled

Prices are only compared within one **market**: platform, softcore or hardcore, ladder or
non-ladder, and game version. Sources are combined per market, and a ladder price is
never blended with a non-ladder one.

**The calendar.** Blizzard publishes each schedule in an article, in a stable format:
"Ladder Season 15 Ends: Monday, November 9, 11 a.m. PST". The app reads that, and
cross-checks it against the announcement on diablo2.io's front page. If the two disagree,
or Blizzard's article cannot be read, you get a notification instead of a silent wrong
date. A date entered on the Seasons page outranks every source. An end nobody has
announced is estimated from past season lengths, and is labelled as an estimate wherever
it appears.

**The phases**, and what each does to prices:

| Phase | When | Recent-sales window |
| --- | --- | --- |
| Launch | First 14 days | Last 3 days of this season. Prices are high and falling |
| Early | Up to day 35 | Last 7 days of this season |
| Mid | Until the end is near | Last 14 days |
| Season ending | Last 21 days | Last 5 days. Prices are sliding |
| Between seasons | End to next start | **Closed:** no range, and alerts pause |

The estimated price uses every sale this season, not just the window (see below).

Three rules follow, and `tests/test_seasons.py` and `tests/test_watch.py` hold them:

- A ladder price never includes a sale from an earlier season.
- Ladder alerts never fire between seasons, when cheap stale listings would look like
  bargains.
- A non-ladder window restarts at each reset, because ladder items have just moved there.

Alert messages carry the seasonal context, so a low price in the last week of a season
reads as what it is. You also get notified when dates are announced, 3 days before a
season ends, when it ends, a day before the next starts, and when it starts.

## How a price is worked out

D2R has no money, so every price is valued in **Ist runes**. A listing may offer
alternatives ("Ber or 2 Lo"): a seller is held to the cheapest, a buyer to the best. A
lot is divided per item; a Traderie listing marked as stock is priced each, however many
the seller has. A listing paid in something with no rate is left out rather
than guessed, and any rate can be overridden on the Market page.

**Rune values** come from one model per market (`rune_model.py`). Every hour (`RATES_POLL_HOURS`) the
collector stores each rune's latest completed sales on Traderie, then fits every rune's
value in Ist at once from every rune-for-rune trade since the season began:

- No rune trade states a value in Ist; each relates two runes. So a Lo value is read off
  the whole web: Lo for Ohm, Ber for Lo, and Ohm for Ist, which never names Lo, all count.
  A mixed payment ("Lo + 4 Ist") is valued as the sum it is.
- Each value is a random walk, so last week's trades still inform today, less than
  today's do; and runes partly move together, because Ist, the unit, moves too.
- As for item prices: outliers are down-weighted, quiet days widen the interval, a reset
  lets every value jump, and the noise levels are fitted, not assumed. A rune named in
  fewer than 5 trades keeps its seed (measured 2026-11-06).
- Identical sales on one day count as at most 5, however many there are: one deal reposted
  all day (133 times "Lo for a Sur" on 2026-12-14) once cut Sur's value by a quarter.

The **Market** page lists every traded rune's and good's value today, with its value in
Ber (or how many an Ist buys) and how far its cheapest open offer sits from it. Click one
to chart it: the model's line and 95% band, and a dot for each day's median trade, its
other side valued at the model's estimate for that day, with its 10 cheapest open offers
beside it; bait prices are hidden and counted. An offer is somebody who has the rune, at
their cheapest alternative, or somebody who wants another rune and pays in this one
("wants 2 Ist, has 5 Um" sells Um at 0.4 Ist). A bundle of runes is listed under its
most valuable one, at the bundle's discount; a bid paid in anything but runes and measured goods is left out.
The rates job fetches them with the trades, so they are as fresh as its last run.
At the top, the page lists the open offers that hand you **Mal or a higher rune for less
than it is worth today**, from sellers ("Ber for 11 Ist") and buyers ("wants 11 Ist, pays
a Ber") alike, deepest discount first; measured goods may make up either side. The
**Holdings** tab records a count per rune and good of what you hold, saved per market (a
ladder stash is not a non-ladder one); once saved, the discounts keep only the offers
those holdings can pay for, with a link to show every one. A picked rune or currency
lists the 10 cheapest offers those holdings can pay for, then the 10 cheapest of the
rest, affordable or not, none twice. An offer with several "or" prices marks the
cheapest, the one its discount is measured by, with its value in Ist. The page also holds the deal
checker and the rates (below). The old Runes, Trade up, Currencies and Rates addresses
redirect to it.
An offer's link opens its listing through the dashboard, which remembers the visit: an
offer already opened is dimmed and marked "seen" on every page that lists it. Offers
posted by `TRADERIE_USERNAME` (yours) are left out: one you posted is not one you can
take.
`python -m d2_trader rune-value lo` prints one rune's value today with its 95% interval
and its last two weeks (`--mode`, `--non-ladder`, `--version` pick the market). Checked on
simulated rune markets (`tests/test_rune_model.py`), the interval held the true value on
93% of days with clean trades and 89% with one trade in twenty a bait price.

**Other currencies** (worldstone shards, keys, perfect gems, statues, essences; the list
is `GOODS_BY_FAMILY` in `currency.py`) are valued in `goods.py` against the runes, after
the runes are fitted: "Ist for 20 Deep Worldstone Shards" reads as 0.05 Ist a shard, at
that day's rune values. A good's readings feed the price model below. Sales offering
alternatives or paid in a mix are left out. Every `GOODS_POLL_HOURS` (3) a job collects each
good's sales, asks and bids, about 90 requests and 11 minutes a market. A good
with fewer than 5 trades is charted, but values nothing else.

The **Market** page charts each good as it does a rune, and checks a deal: type
what you give and what you get ("20 deep shards", "1 ist") for the gain in value, its 95%
interval and the break-even amount. Under 5% either way is fair; a gain the interval
cannot tell from zero is too close to call. A rune offered for goods is ranked under that
rune.

**The estimated price** (and the forum gold rate) come from one model, in `trend.py`.
Prices are not independent from day to day: today's is yesterday's plus a step, and the
steps lean one way for a while. So a price is a hidden level moving as a random walk
with drift, seen through noisy quotes, and fitted with a Kalman filter and smoother:

- Every sale counts. One far from the rest is down-weighted (the further, the less),
  never dropped, and every day's estimate uses the quotes before and after it.
- A day with no trades still has an estimate; its interval widens with the gap.
- At a reset the price may jump, so the model relearns it rather than averaging across.
- The noise levels are fitted to the data, and doubt about them widens the interval.
- One stated assumption: a market price moves at least about 1% a day. Without it the
  fit, on a few months of data, too often decides a price never moves, and overstates
  its confidence.

Checked on simulated random walks where the true price is known (`tests/test_trend.py`):
the 95% interval held the truth on 92-99% of days with clean quotes, and 86-98% when
one quote in twenty was a bait or joke price.

The **recent sales** range beside it is the median and middle half of the window's
sales. Lowest ask and highest bid still ignore bait listings, because a single fake ask
is exactly what an alert must not fire on. Everything is computed from raw listings at
read time, so correcting a rate or a date corrects history.

Known limit: rolls are not priced. A perfect and a low-roll copy of an item land in one
range. Ethereal and non-ethereal copies can be separated per watch.

## Notifications

Notifications are pushed through devkit's shared sender (`d2_trader/devkit_notify.py`,
vendored), which reaches the phone and the workstation, at most once per worker cycle: one
push names the top three (your rules first, then deals, then terror zones and the
calendar) and says how many more fired. The dashboard has no inbox of its own. It
uses the PC's `DEVKIT_NTFY_TOPIC` user variable, which `docker-compose.yml` passes into the
containers; this app has no channel settings of its own. With no topic set, nothing is
sent. A rule fires once per crossing, rearms when the price moves
3% back past the line, and honours a quiet period you choose.

**Item notifications are only for watchlisted items.** An item, rune or good on no
watchlist never sends one, however cheap it gets.

**Rune deals** are for watched runes, and need no rule. After each rates run, every open
offer of a watched rune, Mal or higher (`RUNE_DEAL_FLOOR`), at least 10% under the model's
estimate (`RUNE_DEAL_DISCOUNT`) in the watch's market sends one notification, linking to
the offer. It is valued exactly as
the Market page values it: asks and bids alike, your own left out, bait never counted. An
offer is announced once, and again only if its poster edits it. Ladder deals pause
between seasons. `RUNE_DEALS_ENABLED=false` turns them off.

**Each watched item has an "Only if I can afford it" box** on the dashboard, ticked to
begin with; it saves as you click it. Ticked, and once its market has saved holdings, a
rune deal or watch deal is sent only if those holdings can pay one of its prices outright,
and an "at or below" rule alert only if they are worth, in Ist, at least the price it
reached; a rule held back this way stays armed. An "at or above" rule is about selling,
so it is never held back. Unticked, the item notifies whatever you hold. A market with no
holdings saved sends them all, as the Market page lists every discount until holdings are
saved. A rune on several watchlists sends every rune deal if any one of them is unticked.

**Watch deals** need no rule. After each price run, every open Traderie ask on a watched
item at least 10% under its "Estimated price" (`WATCH_DEAL_DISCOUNT`) sends one
notification, linking to the offer. The estimate is fitted from sales, so an item with no
sales this season has none and sends nothing. Bait is judged against the item's asks and
sales together, your own offers are left out, and an offer is announced once, again only
if edited, however many watchlists hold the item. Ladder deals pause between seasons.
`WATCH_DEALS_ENABLED=false` turns them off.

The dashboard has no login and binds to loopback only. Keep it that way.

In VS Code, `Ctrl+Shift+B` runs the default build task and the task quick-pick
(`Ctrl+Shift+P` → "Run Task") lists everything else, each with a one-line `detail`
explaining what it costs and what it touches.

## Host ports

This checkout is **slot 10** in devkit's `ports.toml`. Every published port
is its conventional base plus the slot:

| Service | Host port |
| --- | --- |
| app | 8010 (the gateway's; the container publishes 18010) |
| postgres | 5442 |

Regenerate the `.env` block for any checkout with
`python <devkit>/scripts/devkit_ports.py <checkout-name>`.

## Layout

```text
d2_trader/               application code
  seasons.py             the reset calendar, phases and price windows (pure)
  stats.py alerts.py     price ranges and alert decisions (pure)
  currency.py markets.py valuing prices in Ist, and what a market is (pure)
  trend.py rune_model.py one price over time; every rune's value at once (pure)
  goods.py deals.py      other currencies through runes; is a trade good? (pure)
  sources/               one module per external site; http.py is the only HTTP path
  services/              everything that combines the database with the above
  web/                   the dashboard
tests/                   tests; test_live_sites.py is the tier scripts/e2e.py runs
scripts/                 project scripts (Python, each with tests)
scripts/hooks/           vendored agent harness — edit upstream in devkit
.devkit.toml      the per-project harness seam (NOT vendored)
docker-compose.yml       the local stack
```

## CI

`.github/workflows/pr-gate.yml` runs lint, tests, and the harness drift check on
every PR. The drift check is only meaningful when it can see devkit — if it prints
"nothing to do (skipping)", the gate is inert and the wiring needs fixing. Locally,
where `DEVKIT_DIR` is usually unset, `pre-commit run devkit-drift --all-files` is the
same check against the devkit rev pinned in `.pre-commit-config.yaml`.

`.github/dependabot.yml` opens weekly dependency PRs, and
`.github/workflows/dependabot-automerge.yml` merges every one of them once the gate
passes, majors included: the gate is the review, so keep it covering what you care
about. To hold one bump back, close it or comment `@dependabot ignore this major
version`: a removed `automerge` label comes back on Dependabot's next rebase.

That auto-merge workflow is **vendored** from devkit, so `sync-devkit.py --check`
compares it byte-for-byte and editing it here shows up as drift. Keep the gate's title
`PR Gate`: the auto-merge workflow waits on it by name, and a rename makes the merge job
inert without turning anything red.

`.github/actions/setup-python-env/` is **yours**, by contrast. devkit shipped it through
that same channel for one release and pulled it back out when two projects turned out to
install in ways `uv sync` cannot express, so it now arrives from `templates/` as a
one-shot copy: nothing compares it, and rewriting its steps to match how this project
installs is the supported move rather than drift. What owning it costs is the other
direction — later devkit fixes to that file never reach here.
