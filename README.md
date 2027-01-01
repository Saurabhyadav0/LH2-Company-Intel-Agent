# Company intelligence agent

Add a company to a Google Sheet. A few minutes later the sheet says whether it is a fit for LH2 AI Labs, how sure
the agent is, what evidence that rests on, and what to ask on the first call.

- **App:** https://company-intel-agent-5au5.onrender.com (free tier: the first load can take a minute)
- **Sheet (editable):** https://docs.google.com/spreadsheets/d/18IIPR5dU3JwBSyA-y2hKFYUEIw38MyX9PizYstoao8w/edit
- **Demo video:** _add link_

## What "fit" means here

LH2 sells licensed datasets, RL environments, evaluations and vetted experts to teams that train AI models, and it
gets data by licensing it from the institutions that own it. So a company can fit in two ways, and the agent judges both:

| Track | Core criterion | Supporting criteria |
|---|---|---|
| **Buyer** | Trains or fine-tunes its own models | Ships agents or models where mistakes are costly; money and hiring are going into it now |
| **Data partner** | Its operations generate scarce, non-public data in LH2's verticals (code, company ops, medical, audio, finance and legal) | Large enough, and plausibly the rights holder, to license it |

A company whose core business is selling training data or labelling is a competitor, so it is `not_fit`.

- `strong_fit`: a core criterion plus a second one on the same track, from two independent sources
- `possible_fit`: a plausible track, but the evidence is inferred, thin or mixed
- `not_fit`: the evidence points away from both tracks, or shows a competitor
- `insufficient_evidence`: there is not enough to decide either way

This is my reading of lh2.ai. The definition lives in one place, [`app/judge.py`](app/judge.py).

## Architecture

```mermaid
flowchart LR
  S[Google Sheet] -->|new rows| W[Web app on Render<br>dashboard, API, scheduler]
  W -->|starts a run| G[GitHub Actions worker<br>Chromium, signals, judge]
  C[GitHub cron, every 15 min] --> G
  G <--> D[(Postgres on Neon)]
  W <--> D
  G -->|verdict| S
```

One codebase runs in both places. `EXECUTION=github` hands runs to an Actions worker; `EXECUTION=inline` runs them in
the web container, which is what `docker compose` does and what any host with 1 GB or more of memory can do.

**One run:** read the sheet, collect signals, save them, judge, save the verdict, write it to the sheet. Each step
is saved before the next starts, and the sheet is re-read between companies.

| Signal | Source | What it tells us |
|---|---|---|
| Website | **Playwright and Chromium**: home page plus up to two internal pages, quoted verbatim | What it builds and for whom |
| Jobs | Greenhouse, Lever and Ashby public APIs | Where the money goes: ML research, data labelling, evaluation roles |
| Open source | Hugging Face and GitHub APIs | Whether it really trains models |
| News | Google News RSS | Funding, launches, partnerships |

## How judgment stays grounded

The LLM reasons, and code checks it. Every collected fact gets an id (`W3`, `J2`) and the model must cite ids. Then
`ground()` in `app/judge.py`:

1. removes any claim whose citation does not exist, or whose numbers are not in the cited fact;
2. resets a criterion to `unknown` if it has no valid citation;
3. lowers `strong_fit` unless two independent sources support it;
4. caps confidence by the number of independent sources cited (one: 50%, two: 75%, three: 88%, four: 95%), and lower
   still if the website was unreadable, claims were removed, or every cited fact was matched by name only.

The dashboard shows the model's own confidence beside the cap and the reason for it. This verifies citations and
numbers; it cannot prove that a sentence is a fair reading of its source, so every claim links to that source.

## What happens when things fail

| Failure | Behaviour |
|---|---|
| Site down, or behind a bot check | Recorded as `failed` or `blocked`; judged on the other signals with confidence capped at 60% |
| LLM quota or outage | Two Gemini models, then Groq. If all fail, signals are kept and only the judgment is retried |
| Sheets API down | The verdict is already in Postgres and is sent on the next run |
| Unexpected error on one company | Contained; retried with backoff and parked after four attempts |
| Worker crashes | Its lease expires in five minutes and the next run carries on |
| Reruns, duplicate rows, two triggers at once | Companies are keyed by domain, writes are upserts and one lease allows one run at a time |
| Someone sorts the sheet mid-run | Rows are found again by domain at write time |

## Why these tools

- **Python and FastAPI:** good Playwright support, and the API docs come for free at `/docs`.
- **Playwright:** many company sites render on the client, so a plain request returns an empty shell.
- **GitHub Actions as the worker:** Render's free instance has 512 MB of memory and 0.1 CPU, too little for Chromium.
  Runners are free for public repos and have far more. The cost is roughly a minute of start-up per run.
- **Neon Postgres:** Render's free database is deleted after 30 days. Neon's is not.
- **Gemini, then Groq:** both have free tiers and accept the same JSON-schema request, so fallback is one loop.
- **Service account for Sheets:** it can open only the sheets shared with it, and no one has to sign in.
- **No agent framework:** the steps are fixed, so plain functions are easier to test and debug than an agent loop.

**Safety.** The sheet is public, so its contents are untrusted. Private network addresses are refused, scraped text is
passed to the model as data, sheet writes use `RAW` so nothing runs as a formula, and robots.txt is respected. The
agent never tries to get past a login or CAPTCHA.

## Use it

- **Add a company:** fill in Company and Website. With only a name, the agent looks the site up in Wikidata.
- **Force a fresh look:** type `rerun` in Status. Otherwise verdicts refresh every 14 days.
- **Query:** `GET /api/companies?fit=strong_fit`, `GET /api/companies/mistral.ai`, `GET /api/runs`
- **Trigger:** `POST /api/run`, or the Run now button

The app checks the sheet every minute while awake. Render's free tier sleeps after 15 minutes without traffic; the
GitHub schedule covers that, though GitHub can start scheduled jobs late.

## Setup

Local, with no accounts except one LLM key:

```sh
cp .env.example .env           # set GEMINI_API_KEY or GROQ_API_KEY, and SHEET_CSV=local_sheet.csv
cp sheet_template.csv local_sheet.csv
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
uvicorn app.main:app           # http://localhost:8000
pytest -q                      # no keys or network needed
```

Deployed: see [SETUP.md](SETUP.md).

## What I would change next

1. A labelled set of 30 to 50 companies, to measure the verdicts and calibrate the confidence caps, which are
   reasoned values and not fitted ones.
2. Stronger identity matching for news, which is found by name only.
3. A paid 1 GB container, so runs start at once and the Actions hop goes away.
4. An alert when a company becomes a strong fit, or its verdict changes.
