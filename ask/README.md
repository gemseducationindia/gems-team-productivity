# Ask GEMS

The chat panel on the GEMS Reports Hub (gemseducationindia/gems-report-hub). A signed-in person types a question; Claude answers
from the same data as the dashboards, limited to what their login can see, and can only read.

## How a question flows

1. The hub seals the question (and the last few turns) to the **Ask GEMS service key** and starts `.github/workflows/ask.yml`
   with the login's id, using the GitHub token sealed to that login (`"ask"` in logins.json, copied into users.json by publish.py).
2. The run (`ask/run.mjs`) opens the question, looks the login up in logins.json and starts **Claude Code** on the Claude plan in
   `CLAUDE_CODE_OAUTH_TOKEN`, with no built-in tools at all: only the read-only tools in `ask/mcp.mjs` (`ask/tools.mjs`), already
   limited to that login's campuses. Claude never sees the service key or the CRM token.
3. The answer is sealed to the asker's own login key and saved as `answers/<id>.enc` on the `ask-answers` branch. The hub polls for
   it and opens it with the key it already has. The public run log only shows that a run happened.

Answers take about a minute (mostly GitHub starting the machine).

## Tools (all read-only)

- `campus_info`: the campus fact files (gems-counsellor-training `campus-fact-files/campuses.js`): 2027-28 fees by grade, one-time fees, transport fees and bus routes, facilities. Public counsellor material, so every login can ask about any campus.

| Tool | Data | Who gets it |
| --- | --- | --- |
| `calling` | Exotel dials, connects, connect rate, talk time (productivity data) | every login, own scope |
| `visits` | visits booked and walk-ins, each lead once | every login, own scope |
| `business` | Business tab: leads, walk-ins, pipeline, applications, admissions, billing | Corporate/Admin, and campus logins with the Business tab |
| `targets` | 2027-28 targets, phasing, capacity | same as `business` |
| `marketing` | marketing audit: spend, leads, enrolments, cost per lead / enrolment by channel | same as `business` |
| `crm_live` | live CRM counts (new leads, walk-ins, visits scheduled, applications), GET requests only | campus logins and Corporate/Admin |

Dashboard data is read from the **Ask GEMS service login** ("Ask GEMS (AI assistant service)", `"service": "ask-gems"`, campuses
all) in this repo's and the marketing audit's logins.json: the refresh publishes its file like any login's, and the run opens it with
`ASK_SERVICE_KEY`. Physical form / bulk-import leads are out of every lead count, as on the dashboards.

## Secrets (this repo, Settings → Secrets and variables → Actions)

- `CLAUDE_CODE_OAUTH_TOKEN`: from `claude setup-token` on the Mac (Claude plan sign-in, about a year).
- `ASK_SERVICE_KEY`: the service login's private key (PKCS8, base64).
- `CRM_TOKEN`: already here for the refresh.

## Renewing keys (Reports Hub → Users → Keys)

Admins renew the keys on the Reports Hub; the home page warns them from 15 days before expiry. A renewal starts
`.github/workflows/ask-admin.yml` (`ask/admin.mjs`) with the request sealed to the service key and a proof only Admin logins can open
(`ask/admin-proof.json`), so other logins can't swap keys. A new Claude token is tested with Claude first, then kept sealed in
`ask/claude.enc` (used instead of the `CLAUDE_CODE_OAUTH_TOKEN` secret). A new Ask GEMS GitHub token is sealed to every login.
Expiry dates are kept in `ask/status.json`; a daily run (6:10 am IST) checks that the Claude sign-in still works.

## The hub's token

A fine-grained GitHub token for **this repo only**, Actions: read and write, Contents: read only. Seal it to every login:

    python ask/seal_token.py "github_pat_..." && git commit -am "Ask GEMS token" && git push

Logins added later in the Users tab get it automatically (the admin's browser seals it); a login added with logins.py needs the
command again. Optional repo variable: none. To use a particular model, set `ASK_MODEL` in the workflow env (default: the plan's default).

## Local test

    ASK_DRY=1 ASK_SERVICE_KEY=... CRM_TOKEN=... ASK_ID=0123456789abcdef ASK_U=<login id> ASK_Q=<sealed question> node ask/run.mjs

prints the answer instead of saving it (needs a signed-in `claude` on the machine).
