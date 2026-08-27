# Shipway → Telegram label automation

Once a day, this job reads the shipping labels for that day's Shipway orders,
merges them into **one PDF**, and posts it to a private Telegram group where the
supplier picks it up and prints.

Runs on GitHub Actions cron. No server, no subscription, ₹0.

```
GitHub Actions cron (23:50 IST)
        ↓
  read labelled orders from Shipway      ← read-only, never books a shipment
        ↓
  drop anything already in state/sent.json   ← dedup gate
        ↓
  download each label, merge into one PDF
        ↓
  sendDocument to the Telegram group
        ↓
  commit state/sent.json back to the repo
        ↓
  on failure → sendMessage to OWNER_CHAT_ID
```

## Verified against the Shipway docs

Confirmed from `apidocs.shipway.com`:

| Fact | Value |
|---|---|
| Auth | HTTP Basic, `email:licence_key` |
| Order read endpoint | `GET https://app.shipway.com/api/getorders` ("GET Orders using diff parameter") |
| Booking endpoint — **never called** | `POST https://app.shipway.com/api/v2orders` |
| Label URL format | `https://app.shipway.com/shipping_labels/<hash>_thermal.pdf` |
| Label field | `awb_response.shipping_url`, with the waybill under `AWB` (capitals) |

A read-only order endpoint existing is what makes this whole design safe: the
job reads `getorders` and never touches `v2orders`, so it cannot book a
shipment or incur an AWB charge no matter how often it runs.

## One thing still to confirm, and one to set

**1. The query parameters `getorders` accepts are not documented** in the
indexed copy of the docs — the page is a JS app and its parameter tables don't
render for crawlers. The job currently sends `status`, `from_date`, `to_date`,
`page`, and `per_page`; unrecognised parameters are usually ignored, but the
filtering may simply not apply. Confirm with:

```bash
export SHIPWAY_EMAIL='you@example.com' SHIPWAY_LICENSE_KEY='...'
export TELEGRAM_BOT_TOKEN='...' TELEGRAM_CHAT_ID='...'
python send_labels.py --probe
```

`--probe` issues **read-only GETs** against the documented read endpoints
(`getorders`, `tracking`, `ndr`) and prints what each returns — status,
top-level keys, how many order records were found, and whether they carry a
usable label URL. It refuses `v2orders` by name, along with any path containing
`push`, `create`, `book`, or `generate`, so it cannot book a shipment.

If the response uses field names this code doesn't recognise, the candidate
lists at the top of `labelbot/shipway.py` are the only place to edit. Lookups
are case-insensitive, so casing differences are already handled.

**2. Set `SHIPWAY_STATUS_FILTER`.** The batch is defined as "orders in a
specific Shipway status". Nobody has told the code which status that is. Until
you set the variable, the job sends *every* labelled order in the window, which
is almost certainly wider than you want. `--probe` output shows the status
strings your account actually uses.

## One-time setup

You have to do these yourself — they can't be automated.

1. **Create the bot.** Message `@BotFather` → `/newbot` → save the token.
2. **Create the group.** A private group with you + the supplier, then add the
   bot as a member.
3. **Get the group `chat_id`.** In the group, send `/start@<botname>`, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read `message.chat.id`.
   It will be negative, often `-100…`.
   ⚠️ If the group is later upgraded to a supergroup, **the `chat_id` changes** and
   the job will start failing. Re-read `getUpdates` and update the secret.
4. **Get your own `chat_id`** for failure alerts: message the bot directly once,
   then re-read `getUpdates`.
5. **Shipway License Key:** Shipway → Profile → Manage Profile.
6. **Keep this repo private.** `state/sent.json` holds order IDs and AWBs.

### Secrets

Settings → Secrets and variables → Actions → **Secrets**:

| Secret | What it is |
|---|---|
| `TELEGRAM_BOT_TOKEN` | From BotFather |
| `TELEGRAM_CHAT_ID` | The supplier group (negative number) |
| `SHIPWAY_EMAIL` | Your Shipway login email |
| `SHIPWAY_LICENSE_KEY` | Profile → Manage Profile |
| `OWNER_CHAT_ID` | Your own chat id, for failure alerts |

### Variables

Same page, **Variables** tab. All optional — unset falls back to the default.

| Variable | Default | What it does |
|---|---|---|
| `SHIPWAY_STATUS_FILTER` | *(none)* | The Shipway status that marks today's batch. **Set this.** |
| `SHIPWAY_BASE_URL` | `https://app.shipway.com/api` | API root |
| `SHIPWAY_ORDERS_PATH` | `/getorders` | Order-fetch path (verified against the docs) |
| `SHIPWAY_ORDERS_METHOD` | `GET` | `GET` or `POST` |
| `LOOKBACK_DAYS` | `1` | How many days back to scan. Bump to `2` if a delayed run ever misses a day. |
| `NOTIFY_EMPTY` | `false` | Post "no new labels" on a quiet day |

## Changing the run time

`.github/workflows/daily-labels.yml`:

```yaml
- cron: "20 18 * * *"   # 18:20 UTC = 23:50 IST
```

**Cron is UTC.** IST is UTC+5:30, so subtract 5h30m from the IST time you want.
If that crosses midnight backwards, the run lands on the previous UTC day —
the job stamps its batch with the IST date, so that stays correct.

| IST | UTC cron |
|---|---|
| 11:50 PM | `20 18 * * *` |
| 6:00 PM | `30 12 * * *` |
| 9:00 AM | `30 3 * * *` |

Scheduled runs only fire from the **default branch**, and free-tier schedules can
be delayed by up to an hour. Don't build anything around exact timing.

## Running it by hand

Actions tab → *Daily shipping labels* → **Run workflow**. `dry_run` defaults to
**true**, so a manual run is safe by default — untick it to actually send.

## Safety properties

- **Read-only against Shipway.** The job never calls a booking endpoint, so it
  cannot create a duplicate shipment or a duplicate AWB charge, no matter how
  many times it runs.
- **Dedup ledger.** `state/sent.json` is keyed by order id and committed back
  after every run. An order already in it is never sent again.
- A ledger that is missing parses as empty; one that is *corrupt* aborts the run
  rather than being read as "nothing sent" and resending the day's labels.
- **Failed labels are not recorded.** If a label won't download, the order stays
  out of the ledger and is retried on the next run, and you get a Telegram alert.
- **An empty batch is a success**, not a failure.
- **Credentials are host-scoped.** Label URLs sit on `app.shipway.com`, so
  Basic auth is attached for that host and withheld from every other,
  including lookalike subdomains — a courier CDN never sees the licence key.
- **Nothing sensitive is logged.** Label URLs are unauthenticated links to
  customer names, addresses, and phone numbers — logs show only the host, and
  the ledger stores order id, AWB, and carrier, never the URL.

## Testing order

There is no Shipway sandbox; every call hits live data.

1. `python -m pytest` — 57 tests, no network, no credentials needed.
2. `python send_labels.py --probe` — confirm the endpoint and the status strings.
3. `python send_labels.py --dry-run` — prints the batch it *would* send.
4. `workflow_dispatch` with `dry_run: true` — same thing, in Actions.
5. Uncheck `dry_run` on a small day. Confirm the PDF lands in the group.
6. Re-run immediately — the second run must send nothing.
7. Only then rely on the schedule.

## Local development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest
```

## Layout

```
send_labels.py                     entrypoint + orchestration
labelbot/config.py                 env parsing, limits, IST handling
labelbot/shipway.py                read-only client, response normalisation, --probe
labelbot/labels.py                 download + merge into one PDF
labelbot/telegram.py               sendDocument / sendMessage
labelbot/ledger.py                 state/sent.json
state/sent.json                    dedup ledger, committed back each run
.github/workflows/daily-labels.yml the daily job
.github/workflows/tests.yml        pytest on every push
```

## Not in v1

Interactive bot commands (`/labels`, `/resend`), multiple suppliers, reprint
flows, any UI.
