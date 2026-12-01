# JobGrab

> **Responsible use.** JobGrab automates actions in your own job-portal accounts. Several portals, including LinkedIn and Naukri, prohibit automated access in their terms, and accounts can be restricted. You are responsible for how you use it. The defaults are conservative: Review mode, dry run, daily caps. Read [SECURITY.md](SECURITY.md). No warranty (MIT).

A multi-agent job hunter that runs on your own machine. It scouts 9 job portals and startup boards, scores each role against your resume, applies for you (or queues roles for one-click approval), reads Gmail for replies about your applications, and writes interview prep for each role.

## Quick start (Windows / macOS / Linux, Python 3.10+)

```bash
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env            # add your Gmail address + App Password
python seed.py path/to/Resume.docx   # loads your resume (and seed/jobs_seed.json if present)
python run.py                   # UI at http://127.0.0.1:8765, scheduler on
```

Then open **Portals & agents** in the UI. For each portal, click **Add login**, enter your email and password, and click **Save securely**. JobGrab tests the login right away.

* Passwords go to **Windows Credential Manager** (via `keyring`), or to a DPAPI-encrypted vault that only your Windows user account can decrypt. They are never written to config, the database or logs, never returned by the API, and only ever typed into that portal's own login page.
* When a session expires, the agents sign in again on their own.
* **OTP or captcha:** LinkedIn and Naukri usually ask for one on a new device. JobGrab doesn't try to bypass it. The portal shows *OTP / captcha*. Click **Finish login**, complete it once in the window that opens, and the session is saved.
* Each portal has its own mode: **Auto-apply**, **Review first** or **Off**. LinkedIn starts in Review first because it's the strictest about bots.
* **Answer bank (zero-touch applying):** every question met on a form is stored with a proposed answer (from Settings, your resume and fixed rules). Approve once — by question or a whole type — and it's used on every form asking it, similar wording included (`{company}` / `{title}` are filled in per job). Jobs missing only answers wait and re-queue themselves when you approve. `python run.py --collect` walks queued forms without submitting to gather questions up front.
* **Results:** one final outcome per job — applied (confirmation seen), waiting for answers, needs a company account, login needed, blocked by a check, failed (auto-retried up to 3 times), closed — with CSV export.
* **Time zones:** US roles are skipped, and remote roles are kept only when the team works within 5 hours of India time (change `apply.rules.max_remote_tz_gap_hours` / `skip_us`). On-site roles abroad are unaffected.
* **Remote boards (no accounts):** Himalayas, Jobicy, Remote OK and We Work Remotely are read through their public feeds twice a day; only roles open to India (worldwide / APAC / India) within your time-zone limit are kept, and you apply on the employer's own page. Listings stay credited to and linked to their board.

## Daily schedule (IST, change it in Settings)

| When | What runs |
|---|---|
| 09:00 | 9 portal scouts (3 in parallel) → ATS boards → enrich JDs → score → apply/queue → prep → mail |
| 18:00 | the same cycle again, which catches postings made during the day |
| every 3 h | startup and company boards (Greenhouse, Lever, Ashby APIs) + re-score |
| every 30 min | Gmail reply check |

JobGrab runs on localhost, so cycles only happen while `python run.py` is running and the machine is awake. **Missed runs catch up:** if the laptop was asleep at 09:00 and you open it at 11:30, the morning cycle starts within a minute. It never runs the same slot twice.

### Start automatically

| OS | One-time setup |
|---|---|
| Windows | `powershell -ExecutionPolicy Bypass -File autostart\windows_install.ps1` registers JobGrab to start at logon, plus wake timers at 08:55 and 17:55. Turn on *Allow wake timers* in Power Options. |
| macOS | copy `autostart/macos_launchd.plist` to `~/Library/LaunchAgents/`, fix the paths, then `launchctl load` it |
| Linux | `autostart/linux_systemd.service` as a systemd user unit |
| Manual | double-click `autostart/start_jobgrab.bat` (opens the UI too) |

A lid-closed laptop on battery won't wake reliably. Keep it plugged in, or accept that the catch-up run happens when you open it.

## Agents

| Agent | Does | Source of truth |
|---|---|---|
| `scout:<portal>` | searches 8 role queries × your cities, last 3 days | `jobgrab/portals.py` |
| `scout:ats` | public job-board APIs for a startup watchlist | `ats_watchlist` in Settings |
| `enrich` | opens each new posting and pulls the full JD | |
| `score` | resume vs JD → 0–100, with breakdown, matches and gaps | `jobgrab/scoring.py` |
| `apply` | review or auto mode, per-portal daily cap, human-like delays, dry run, screenshots | `jobgrab/agents.py` |
| `mail` | Gmail via IMAP. Keeps only replies tied to your applications or recruiter replies about roles | |
| `prep` | role-family questions, JD skill deep dives, gap plan, STAR stories | `jobgrab/prep.py` |

## Scoring

`45% skills coverage + 20% title/seniority + 15% location preference + 15% pay vs target + 5% domain edge`, minus 8 points if the JD asks for more years than your resume shows. If the JD hasn't been fetched yet, skills are scored neutral (50) and the role is tagged *JD pending*. When pay isn't posted, the band is estimated from company tier × seniority × location and labelled *est.*

## Safety defaults. Read these before you switch to auto.

* **Dry run is ON.** The apply agent walks every form, fills it, takes a screenshot at the final Submit, and stops there. Check the screenshots in **Applications**, then turn dry run off in Settings.
* **Review mode is ON.** Roles with score ≥ 78 go to the Review queue. Auto mode submits everything at or above the threshold.
* **Cap: 15 applications per portal per day**, with 25–70 s between applications.
* **Unknown screening questions stop the agent.** If a required field isn't covered by your Screening answers, the job is marked `needs_manual`. The agent never guesses.
* **LinkedIn and Naukri prohibit automated applying in their terms.** Accounts that apply in bursts get restricted. The caps and delays reduce that risk but don't remove it. Keep LinkedIn in review mode with a low cap, or leave it out of `portals_enabled`.
* The server only listens on `127.0.0.1`. To reach it from your phone, set `JOBGRAB_HOST=0.0.0.0` and `JOBGRAB_TOKEN=<long random string>` and put it behind Tailscale, or a VPN of your choice.

## When a portal stops returning jobs

Portals change their HTML. Open **Agent runs**, expand the scout's log, then update that portal's selector lists in `jobgrab/portals.py`. Each field takes a list of fallback selectors. If every card selector fails, a generic link harvester (`link_re`) still picks up job URLs, so a markup change means fewer fields, not zero jobs.

## Gmail setup

1. Turn on 2-Step Verification in your Google Account.
2. Google Account → Security → App passwords → create one for "Mail".
3. Put it in `.env` as `JOBGRAB_GMAIL_APP_PASSWORD`. Mailbox access is read-only (`readonly=True`), and only job-related messages are stored.

## Optional: company-specific prep questions from an LLM

Set `ANTHROPIC_API_KEY` in `.env`. Prep packs then get 8 extra questions per role, generated from the full JD.

## Files

```
run.py            entrypoint (UI + scheduler | --once | --resume | --connect)
seed.py           load resume + researched roles, export web/demo-data.json
jobgrab/          config, db, skills, scoring, salary, prep, portals, browser, agents, scheduler, server
web/index.html    the whole UI (falls back to demo-data.json when the backend is off)
data/             SQLite DB, config.json, browser sessions, screenshots  (git-ignore this)
```

## Testing every job without sending anything

```bash
python run.py --test-all            # practice-run all queued jobs (fills forms, stops before Submit)
python run.py --test-all --limit 20 # just the top 20
```

This writes `data/reports/test_<time>.html`, which shows which jobs would go through and where the others stopped. It also writes `debug_bundle_<time>.zip`, holding screenshots, page copies and the form fields of every failure. Upload the zip to get the failures fixed.

## Answer bank

`python run.py --precheck`, or **Answer bank → Re-check all jobs**, reads the questions on every Greenhouse job before any browser opens. Every required question your settings don't cover appears once on the **Answer bank** page, however many jobs ask it. Answer them, then click **Apply to N ready jobs**.

## Make it yours

* **Settings:** target pay, locations and their weights, screening answers, apply mode.
* `data/config.json` holds the same settings as JSON. Add `target.domain_keywords` (e.g. `["fintech", "payments"]`) to score roles in your industry higher.
* `data/stories.json` holds your STAR interview stories. If it's missing, JobGrab builds them from the quantified lines in your resume.
* No AI account is needed. To get extra company-specific interview questions, add your own `ANTHROPIC_API_KEY` to `.env`.

## For maintainers: publishing a release

Keep personal settings in `private/`: `config.json`, `stories.json`, `release_denylist.txt`. Then run:

```bash
python release.py      # -> dist/jobgrab-<version>.zip
```

The build refuses to run if any shipped file contains an email, an Indian mobile number, or a word from your denylist.
