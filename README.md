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

## Two things to confirm before the first live run

**1. The Shipway order-fetch endpoint is a best guess.** `apidocs.shipway.com`
was unreachable from the environment this was built in, so the default path
(`https://app.shipway.com/api/getOrders`) has not been verified against the real
API. Confirm it before trusting a scheduled run:

```bash
export SHIPWAY_EMAIL='you@example.com' SHIPWAY_LICENSE_KEY='...'
export TELEGRAM_BOT_TOKEN='...' TELEGRAM_CHAT_ID='...'
python send_labels.py --probe
```

`--probe` issues **read-only GETs** against a handful of likely paths and prints
what each returns — status, top-level keys, how many order records were found,
and whether they carry a usable label URL. It refuses to touch any path
containing `push`, `create`, `book`, `generate`, or similar, so it cannot book a
shipment. Set `SHIPWAY_ORDERS_PATH` (and `SHIPWAY_ORDERS_METHOD`, if the
endpoint wants POST) to whatever answers.

If the response uses field names this code doesn't recognise, the candidate
lists at the top of `labelbot/shipway.py` are the only place to edit.

**2. Set `SHIPWAY_STATUS_FILTER`.** The batch is defined as "orders in a specific
Shipway status". Nobody has told the code which status that is. Until you set
the variable, the job sends *every* labelled order in the window, which is
almost certainly wider than you want. `--probe` output shows the status strings
your account actually uses.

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
| `SHIPWAY_ORDERS_PATH` | `/getOrders` | Order-fetch path — confirm with `--probe` |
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
- **Nothing sensitive is logged.** Label URLs are unauthenticated links to
  customer names, addresses, and phone numbers — logs show only the host, and
  the ledger stores order id, AWB, and carrier, never the URL.

## Testing order

There is no Shipway sandbox; every call hits live data.

1. `python -m pytest` — 50 tests, no network, no credentials needed.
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
