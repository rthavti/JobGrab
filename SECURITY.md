# Security model

JobGrab is **local-first**. It runs on your own computer. There is no JobGrab server, account or telemetry, and none of your data leaves your machine except:
- what you send to the job portals themselves,
- Gmail reads over IMAP,
- optionally, a job description sent to the LLM provider you configure with your own API key.

## What is protected, and how

| Asset | Protection |
|---|---|
| Portal passwords | OS keychain via `keyring` (Windows Credential Manager, macOS Keychain, Secret Service). Fallback on Windows: DPAPI, which only your Windows account can decrypt. Never stored as plain text, never logged, never returned by the API. |
| Portal sessions | Chromium profiles in `data/browser/`, readable only by your OS user. Anyone with access to your user account can use them. Lock your PC. |
| Gmail | App Password in `.env`, read-only IMAP (`readonly=True`). Only job-related messages are stored. |
| Local web UI / API | Binds to `127.0.0.1` only. A random per-install token (`data/.token`) is required on every API call. Host header allow-list (stops DNS rebinding), Origin check (stops cross-site requests), CSP, `X-Frame-Options: DENY`, no CORS. |
| Remote access | Refused unless `JOBGRAB_TOKEN` (24+ chars) is set. Use it only behind Tailscale or a VPN, never port-forwarded to the internet. |

## Your checklist
- Keep `data/`, `.env` and `private/` out of git. `.gitignore` already excludes them.
- Use a Google **App Password** for Gmail, never your real password. Revoke it from your Google account if your laptop is lost.
- To wipe everything: delete `data/`, then remove the `jobgrab` entries from Credential Manager.

## Reporting a vulnerability
Open a private security advisory on the GitHub repository. Please don't open a public issue.
