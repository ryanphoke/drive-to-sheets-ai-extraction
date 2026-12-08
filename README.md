# Google Drive to Google Sheets AI Document Extraction (Claude)

[![tests](https://github.com/ryanphoke/drive-to-sheets-ai-extraction/actions/workflows/tests.yml/badge.svg)](https://github.com/ryanphoke/drive-to-sheets-ai-extraction/actions/workflows/tests.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Drop PDFs (invoices, client intake forms, letters) into a Google Drive folder. A few
minutes later each one is a row in a Google Sheet, and the file has been moved to a
**Processed** folder. Anything that can't be trusted (a total that doesn't add up, a
form with no name, a file that isn't a document at all) goes to **Needs review** with
the reason written down, and someone gets a Slack message or email about it.

**About 3 cents per document** · runs on your computer or in Google Cloud ·
[adapts to your own document types](docs/CUSTOMIZING.md)

<!-- Demo GIF: save it as docs/images/demo.gif, then replace this comment with:
![Demo: PDFs dropped into Drive become rows in Google Sheets](docs/images/demo.gif)
-->

**Before:** a folder of PDFs

![Drive inbox full of PDFs](docs/images/before-drive-inbox.png)

**After:** one row per document, on a tab for each type

![Invoices tab filled in](docs/images/after-sheet-invoices.png)

**Problem files** go to *Needs review*, and the Log tab says why

![Needs review folder](docs/images/after-needs-review.png)

![Log tab with the reason for each file](docs/images/after-log-tab.png)

## What it does

```mermaid
flowchart LR
    A[Drive inbox folder] -->|poll every 3 min| B[Download new PDF]
    B --> C[Claude reads the PDF<br/>returns fixed JSON fields]
    C --> D{Validate}
    D -->|OK| E[Row on Invoices / Intake Forms / Letters tab]
    E --> F[Move to Processed]
    D -->|problem| G[Reason on Log tab]
    G --> H[Move to Needs review]
```

- **Polls the folder** every few minutes. That is simpler and more reliable than Drive
  push notifications, which need a public HTTPS server.
- **Claude reads the PDF directly**, including scans: there is no separate OCR step.
  Structured outputs keep the reply to a fixed JSON shape, so every
  document produces the same columns.
- **Validates before writing**: required fields present, dates parse, amounts are
  numbers, subtotal + tax = total, due date not before invoice date, a client has at
  least one way to be contacted, and so on.
- **Sorts the files**: good ones to *Processed*, problem ones to *Needs review*, with
  the reason on the Sheet's **Log** tab and in the log file.
- **Never processes a file twice**: each file ID is recorded in a hidden `_state` tab
  in the Sheet (or a local JSON file). A file that comes back into the inbox is just
  moved again, and an exact duplicate upload (same content, new name) goes to
  *Needs review*.
- **Recovers from failures**: a rate limit or network error leaves the file in the
  inbox for the next poll (up to 3 tries). A crash between writing the row and moving
  the file never produces a duplicate row.
- **Tells someone**: when files go to *Needs review*, it sends one Slack message or
  email per batch, listing each file and the reason.
- **Runs anywhere**: on an office computer, or as a scheduled Google Cloud job that
  needs no machine left on and no key file ([docs/DEPLOY.md](docs/DEPLOY.md)).
- **Safe to write to Sheets**: text from a PDF can't turn into a spreadsheet formula,
  and IDs like `00123` keep their leading zeros.

### Fields extracted

| Invoices | Intake forms | Letters |
|---|---|---|
| Vendor, vendor address | Full name, date of birth | Letter date |
| Invoice #, invoice date, due date | Email, phone, address | From (name, organization) |
| Bill to, currency | Form date | To |
| Subtotal, tax, total | Service requested | Subject |
| Line items (count + detail) | Household size, referral source | Summary (1–2 sentences) |
| Notes | Emergency contact + phone, consent signed | Action required? Deadline |

Need different fields, or receipts, W-9s or purchase orders?
[docs/CUSTOMIZING.md](docs/CUSTOMIZING.md) shows how to add a field or a whole document
type in two files.

---

## Try it in two minutes (no Google setup)

You need Python 3.10+ and Claude credentials.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

ant auth login            # or: set ANTHROPIC_API_KEY (see step 9)
python -m drive_extractor extract samples/invoice_northwind_office_supply_INV-20417.pdf
python -m drive_extractor extract samples/invoice_brightline_printing_BP-5531.pdf   # -> needs_review
```

It prints the extracted fields, the validation result, and the token count.

---

## Setup

Most of this is a one-time Google Cloud setup. It takes about 15 minutes. You need a
Google account that can create a Cloud project (a personal Gmail account works).

### Step 1: Create a Google Cloud project

1. Go to <https://console.cloud.google.com/>.
2. Click the project picker at the top of the page, then **New Project**.
3. Name it (for example `drive-extractor`) and click **Create**.
4. Make sure the new project is selected in the project picker before continuing.

> **New project not in the list?** The picker opens on the **Recent** tab, which only
> shows projects you've opened. Look under the **All** tab, and check the bell icon
> (top right): creation can take a minute, and any error appears there. An existing
> project, such as *My First Project*, works just as well.

![Create project](docs/images/01-create-project.png)

### Step 2: Turn on the Drive and Sheets APIs

1. Open **APIs & Services → Library** (or go to
   <https://console.cloud.google.com/apis/library>).
2. Search for **Google Drive API**, open it, and click **Enable**.
3. Go back to the Library, search for **Google Sheets API**, and click **Enable**.

![Enable APIs](docs/images/02-enable-apis.png)

> If you skip this, `check` reports *"Enable the Google Drive API for your Google Cloud
> project"*. After enabling, wait a minute before retrying.

### Step 3: Create a service account

A service account is a robot Google user. The program signs in as this account, so it
can only see the folder and Sheet you share with it.

1. Open **IAM & Admin → Service Accounts**.
2. Click **+ Create service account**.
3. Name: `drive-extractor`. Click **Create and continue**.
4. **Skip the "Grant this service account access to project" step.** It needs no
   project roles. Click **Continue**, then **Done**.
5. Copy the account's email address. It looks like
   `drive-extractor@your-project.iam.gserviceaccount.com`. You need it in steps 6 and 8.

![Create service account](docs/images/03-create-service-account.png)

### Step 4: Download a key for the service account

1. Click the service account you just created, then the **Keys** tab.
2. **Add key → Create new key → JSON → Create.** A `.json` file downloads.
3. Move it into this project folder and rename it `service-account.json`. It is
   already in `.gitignore`.

![Create key](docs/images/04-create-key.png)

> **Treat this file like a password.** Anyone with it can open whatever you share
> with the service account. Don't email it or commit it.

> **"Service account key creation is disabled"?** Google Workspace organizations
> created since 2024 block key downloads by default
> (`iam.disableServiceAccountKeyCreation`). Personal Gmail accounts don't have this
> restriction. To allow keys for this one project:
>
> 1. **Give yourself the permission.** Open **IAM & Admin → Manage resources**
>    (<https://console.cloud.google.com/cloud-resource-manager>), tick the checkbox on
>    your **organization** row (the building icon at the top), and in the right-hand
>    panel's **Permissions** tab click **Add principal**: your email, role
>    **Organization Policy Administrator**, **Save**. If that's greyed out, a Workspace
>    super admin must first give you **Organization Administrator** (or do this step
>    for you).
> 2. **Turn the policy off for the project.** Switch back to the project, then **IAM &
>    Admin → Organization Policies →** search *"Disable service account key creation"*
>    **→ Manage policy → Override parent's policy → Add a rule → Enforcement: Off →
>    Set policy.**
>    **There may be two policies with this same name**: `iam.disableServiceAccountKeyCreation`
>    and `iam.managed.disableServiceAccountKeyCreation` (check **Constraint ID** under
>    *Constraint details*). Either one blocks keys, so turn off both.
> 3. Wait a few minutes (changes can take up to 15) and create the key again. If it
>    still fails, the error lists the policy ID that's still blocking.
>
> Optional: once the key is downloaded, set the policy back to *Inherit parent's
> policy*. Keys you've already created keep working; only new ones are blocked.

### Step 5: Create the Drive folders

In Google Drive, create:

```
Document Inbox/          <- people drop PDFs here
├── Processed/
└── Needs review/
```

You can skip the two subfolders: the program creates them inside the inbox on its first
run. Creating them yourself lets you name them and avoids surprises.

![Drive folders](docs/images/05-drive-folders.png)

### Step 6: Share the inbox folder with the service account

1. Right-click **Document Inbox → Share**.
2. Paste the service account email from step 3.
3. Set the role to **Editor** (it needs to move files).
4. Untick **Notify people**, since the robot has no inbox, and click **Share**.

The subfolders inherit the sharing.

![Share folder](docs/images/06-share-folder.png)

> **Shared Drive?** Add the service account as a member of the Shared Drive with the
> **Content manager** role instead.

### Step 7: Copy the folder ID

Open the inbox folder. The ID is the last part of the address bar:

```
https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz012345
                                       └────────── folder ID ──────────┘
```

It goes in `.env` as `INBOX_FOLDER_ID` in step 10. You can paste either the ID or the
whole URL.

![Folder ID](docs/images/07-folder-id.png)

### Step 8: Create the Google Sheet and share it

1. Create a blank Google Sheet (<https://sheets.new>) and name it, for example
   *Document Intake*.
2. **Share** it with the same service account email, as **Editor**.
3. Copy the Sheet's URL from the address bar. It goes in `.env` as `SPREADSHEET_ID`
   in step 10. The whole URL works; the program pulls the ID out of it.

The program creates the **Invoices**, **Intake Forms**, **Letters** and **Log** tabs
and the hidden **_state** tab on first run.

![Share sheet](docs/images/08-share-sheet.png)

> The Sheet must be created by you, not by the program. Service accounts have no
> Drive storage of their own, so they can't own files.

### Step 9: Claude credentials

Use one of these:

- **Sign in (simplest on your own computer):** install the `ant` CLI and run
  `ant auth login`. The program picks the sign-in up automatically, so no key is stored
  in the project.
- **API key (servers):** create a key at <https://platform.claude.com/settings/keys>
  and put it in `.env` as `ANTHROPIC_API_KEY=...`.

### Step 10: Install, configure, check

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -e .
cp .env.example .env      # Windows: copy .env.example .env
```

Edit `.env`:

```ini
GOOGLE_SERVICE_ACCOUNT_FILE=service-account.json
INBOX_FOLDER_ID=https://drive.google.com/drive/folders/1AbCdEf...
SPREADSHEET_ID=https://docs.google.com/spreadsheets/d/1XyZ.../edit
```

Then let the program check everything:

```bash
python -m drive_extractor check
```

```
Checking setup...

  [ OK ] Service account key loaded: drive-extractor@your-project.iam.gserviceaccount.com
  [ OK ] Google accepted the service account key
  [ OK ] Inbox folder: Document Inbox
  [ OK ] Processed folder: Processed
  [ OK ] Needs review folder: Needs review
  [ OK ] 0 PDF(s) waiting in the inbox
  [ OK ] Spreadsheet: Document Intake (tabs ready)
  [ OK ] Claude API reachable, model claude-opus-5-5
  [ OK ] Needs-review notifications: off (optional, see README)

All checks passed. Start it with: python -m drive_extractor run
```

Every failed check says how to fix it, for example *"Share it with
drive-extractor@… as Editor (README steps 6 and 8)"*.

![check output](docs/images/10-check-output.png)

---

## Running it

```bash
python -m drive_extractor run          # polls every POLL_INTERVAL_SECONDS until Ctrl+C
python -m drive_extractor run --once   # one pass, then exit: for cron / Task Scheduler
```

To see it work, upload everything in [samples/](samples/) to the inbox folder. Six files
end up in *Processed* and four in *Needs review*:

| Sample | Result | Why |
|---|---|---|
| `invoice_northwind_office_supply_INV-20417.pdf` | Processed | |
| `invoice_greenleaf_catering_GL-1182.pdf` | Processed | US-style dates normalized |
| `intake_form_maria_lopez.pdf` | Processed | |
| `intake_form_daniel_okafor.pdf` | Processed | No email, but a phone number is enough |
| `letter_hartwell_foundation_grant_award.pdf` | Processed | Deadline 2027-01-15 extracted |
| `letter_oakridge_lease_renewal.pdf` | Processed | Deadline 2027-01-31 extracted |
| `invoice_brightline_printing_BP-5531.pdf` | Needs review | Subtotal 450.00 + tax 37.13 ≠ total 512.13 |
| `intake_form_unsigned_blank.pdf` | Needs review | No name; no phone or email |
| `flyer_winter_coat_drive.pdf` | Needs review | Not an invoice, form or letter |
| `meeting_notes.txt` | Needs review | Not a PDF |

![Terminal run](docs/images/terminal-run.png)

### Running it all the time

- **Google Cloud (recommended for clients):** a Cloud Run job that Cloud Scheduler
  starts every few minutes. No computer stays on, and no key file is needed in the
  cloud. Step-by-step: [docs/DEPLOY.md](docs/DEPLOY.md).
- **Simplest:** leave `python -m drive_extractor run` running on an always-on machine.
- **Linux/macOS cron**, every 5 minutes:
  ```cron
  */5 * * * * cd /opt/drive-extractor && .venv/bin/python -m drive_extractor run --once
  ```
- **Windows Task Scheduler:** create a task that repeats every 5 minutes, running
  `C:\path\to\project\.venv\Scripts\python.exe` with arguments
  `-m drive_extractor run --once` and *Start in* set to the project folder.
- **systemd:** run `python -m drive_extractor run` as a service with `Restart=always`.

`--once` exits with code 0 if all went well, 1 if any file hit an unexpected error, and 2
for a setup problem such as rejected credentials.

---

## The "Needs review" workflow

1. Open the **Log** tab. Each row has the file (as a link), the status, the
   document type, and the reason, such as
   `Totals don't add up: subtotal 450.00 + tax 37.13 = 487.13, but total is 512.13`.
2. Fix the problem: enter the row by hand, contact the vendor, or get a better scan.
3. **To run a file through again**, delete its row from the hidden `_state` tab
   (right-click a tab → **Show hidden sheets**) and move it back to the inbox. Without
   that step it is moved straight back, which is what stops anything being processed
   twice.

What sends a file to *Needs review*:

| Check | Example reason |
|---|---|
| Not a PDF / too large / unreadable | `Not a PDF (text/plain)` |
| Not one of the three document types | `Not a recognized document type` |
| Claude unsure of the type | `Claude was not confident this is a letter` |
| Required field missing | `Missing required field: invoice_number` |
| Date doesn't parse or is impossible | `due_date is not a valid date: 'upon receipt'` |
| Amount isn't a number | `total is not a number: 'see attached'` |
| Totals don't add up | `Totals don't add up: …` |
| No contact details on a form | `No way to contact the client: both email and phone are missing` |
| Exact duplicate of a processed file | `Duplicate of INV-20417.pdf, processed 2026-12-08 09:30:00` |
| Repeated temporary errors | `Failed after 3 attempts: Claude rate limit reached` |

Warnings (line items that don't sum to the subtotal, a letter that asks for action with
no deadline) are written to the Log, but the file still counts as processed.

### Getting notified

When a polling pass sends anything to *Needs review*, the program sends **one** message
listing each file (as a link) and its reason. Set up either or both:

- **Slack:** create an *Incoming Webhook* for a channel
  (<https://api.slack.com/messaging/webhooks>) and put its URL in `.env` as
  `SLACK_WEBHOOK_URL`.
- **Email:** set `NOTIFY_EMAIL_TO` and the `SMTP_*` settings in `.env`. For Gmail use
  `SMTP_HOST=smtp.gmail.com`, your address as `SMTP_USERNAME`, and an
  [app password](https://myaccount.google.com/apppasswords) as `SMTP_PASSWORD`. Your
  normal password won't work.

Then send a test message:

```bash
python -m drive_extractor test-notify
```

A failed notification is logged and never stops files from being processed.

---

## Configuration

All settings live in `.env`; see [.env.example](.env.example).

| Setting | Default | Meaning |
|---|---|---|
| `GOOGLE_SERVICE_ACCOUNT_FILE` | (required locally) | Path to the JSON key. Not used on Cloud Run |
| `INBOX_FOLDER_ID` | (required) | Folder URL or ID |
| `SPREADSHEET_ID` | (required) | Sheet URL or ID |
| `PROCESSED_FOLDER_ID`, `NEEDS_REVIEW_FOLDER_ID` | subfolders of the inbox | Use folders elsewhere |
| `ANTHROPIC_API_KEY` | (from `ant auth login`) | Claude API key |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Claude model |
| `CLAUDE_EFFORT` | `medium` | `low` / `medium` / `high`. Use `high` for handwriting or poor scans |
| `CLAUDE_REFUSAL_FALLBACK` | `true` | If a safety filter declines a document, retry it on another model in the same call |
| `POLL_INTERVAL_SECONDS` | `180` | Seconds between polls (minimum 30) |
| `MAX_ATTEMPTS` | `3` | Temporary failures before a file goes to *Needs review* |
| `MAX_FILES_PER_RUN` | `0` (no limit) | Process at most this many files per poll; the rest wait for the next one |
| `SLACK_WEBHOOK_URL` | (off) | Slack Incoming Webhook for *Needs review* messages |
| `NOTIFY_EMAIL_TO` | (off) | Comma-separated addresses for *Needs review* emails |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` | port `587` | Mail server for those emails (port 465 uses SSL) |
| `NOTIFY_EMAIL_FROM` | `SMTP_USERNAME` | Sender address |
| `STATE_BACKEND` | `sheet` | `sheet` (hidden `_state` tab) or `file` (`STATE_FILE`) |
| `LOG_FILE` | `logs/drive_extractor.log` | Rotating log file. Leave empty for console only |
| `LOG_LEVEL` | `INFO` | `DEBUG` shows more |

### Cost

Each document is one Claude request. Measured on the nine sample PDFs with
`claude-opus-5-5` at medium effort:

| | Per document (average) |
|---|---|
| Input tokens | about 5,000 |
| Output tokens | about 400 |
| **Cost** | **about $0.03** |

That's roughly **$30 per 1,000 one-page documents**, at Claude Opus 5.5 rates of $4 per
million input tokens and $20 per million output tokens (December 2026). Longer documents
cost proportionally more. `extract` prints the token count for any file you want to
price. The Google side is free when run locally, and usually within the free tiers on
Google Cloud ([docs/DEPLOY.md](docs/DEPLOY.md#cost)).

---

## Tests

```bash
pip install -e ".[dev]"
pytest                          # offline: Drive, Sheets and Claude are faked
```

The offline suite runs every sample document through the full pipeline. It covers
sorting, Sheet rows and formatting, the Log tab, idempotency (second run, a file put
back in the inbox, a failed move, lost state, duplicate uploads), retry and give-up on
temporary errors, bad credentials, every validation rule, the Claude request shape and
error handling, and formula-injection escaping.

To check the real model against the samples (costs a few cents):

```bash
RUN_LIVE_CLAUDE=1 pytest -m live -v           # PowerShell: $env:RUN_LIVE_CLAUDE=1; pytest -m live -v
```

Regenerate the samples with `python scripts/make_sample_pdfs.py`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Cannot open the inbox folder (404)` | The folder isn't shared with the service account email, or the ID is wrong. Step 6. |
| `Enable the Google Drive API…` | Step 2, then wait a minute. |
| `Google rejected the service account key` | The key was deleted or the account disabled: make a new key (step 4). Also check the computer's clock. |
| `Spreadsheet not found` | Share the Sheet with the service account as Editor (step 8). |
| Files are written to the Sheet but not moved (`insufficientFilePermissions`) | The service account needs **Editor** on the inbox *and* both destination folders. If the destination folders are outside the inbox, share them too. In a Shared Drive, use **Content manager**. |
| `Claude credentials were rejected` | Run `ant auth login`, or check `ANTHROPIC_API_KEY`. The run stops without touching any file. |
| A file keeps coming back to *Processed* | It's already in `_state`. See "To run a file through again" above. |
| Nothing happens | `LOG_LEVEL=DEBUG python -m drive_extractor run --once` and read `logs/drive_extractor.log`. |

---

## Project layout

```
src/drive_extractor/
  cli.py            check / run / extract / test-notify commands
  pipeline.py       one polling pass: decide -> write -> record -> move
  extractor.py      Claude request (PDF in, structured JSON out) and error handling
  schema.py         the fields to extract and the Sheet columns
  validation.py     the rules that decide Processed vs Needs review
  drive.py          Drive: list, download, move, find/create folders
  sheets.py         Sheets: tabs, rows, formula-safe cells
  state.py          processed-file tracking (hidden tab or JSON file)
  notify.py         Slack / email messages for Needs review
  config.py         settings from .env
samples/            10 sample documents (fictional organizations and people)
scripts/            sample and placeholder-image generators
tests/              offline test suite + opt-in live Claude test
docs/               Cloud deployment, customizing guide, screenshots
Dockerfile          container for the Cloud Run job
.github/workflows/  runs the tests on every push
```

## Security notes

- The service account can only see what you share with it. Share one folder and one
  Sheet, nothing else.
- `service-account.json` and `.env` are in `.gitignore`. Keep them out of email and
  chat.
- Document contents are sent to the Claude API for extraction. Check that this fits
  your organization's data policies before processing sensitive records.
- Extracted text is always written to the Sheet as plain text, so a malicious PDF
  can't inject a spreadsheet formula.
- On Google Cloud there is no key file at all, and the Claude key lives in Secret
  Manager.

## License

[MIT](LICENSE)
