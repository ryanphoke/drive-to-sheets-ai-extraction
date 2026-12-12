# Runbook: day-to-day use and "what if"

For the people who use the system every day, not developers. The [README](../README.md) has the full setup and technical details.

## What it does, in one paragraph

Every few minutes it looks in your **Inbox** folder on Google Drive. Each new PDF is read by Claude, checked, and written to your Google Sheet: invoices on the **Invoices** tab, intake forms on **Intake Forms**, letters on **Letters**. Good files move to **Processed**. Anything doubtful moves to **Needs review**, with the reason on the **Log** tab, and you get one email or Slack message listing them. If you use email intake, PDFs attached to Gmail messages with the **Invoices** label are saved into the Inbox first. If QuickBooks is connected, each good invoice also becomes a bill in QuickBooks.

## Everyday use

| You want to… | Do this |
|---|---|
| Add documents | Drop PDFs into the **Inbox** folder, or put the **Invoices** label on the email in Gmail |
| See what came in | Open the Sheet. Newest rows are at the bottom of each tab |
| See why something wasn't processed | **Log** tab, *Reason* column. The file name is a link to the document |
| Find the original document | Click the file link in the Sheet row |

## Handling "Needs review" (a few minutes a week)

1. Open the **Log** tab and filter *Status* to `needs_review` (the *Moved To* column also says "Needs review").
2. Read the reason. Most common, and what to do:
   - **Totals don't add up:** check the invoice. If the vendor made a mistake, contact them. If the scan is poor, rescan it.
   - **Missing required field:** the document really is missing it, or it's unreadable. Enter the row by hand or get a better copy.
   - **Same invoice as another file:** it's already on the Invoices tab, so usually nothing to do. Delete the extra copy.
   - **Not a recognized document type:** it's not an invoice, form or letter. Nothing to do.
   - **Not sent to QuickBooks:** the row is on the Sheet, but QuickBooks refused it for the reason given (for example, a foreign currency). Enter the bill in QuickBooks by hand.
3. **To run a file through again after fixing it:** unhide the `_state` tab (right-click any tab → *Show hidden sheets*), delete that file's row, and move the file back into Inbox.

## Changing things yourself (no code)

| Change | Where |
|---|---|
| How documents are read: date format, which box holds the invoice number for a vendor, what to ignore | `instructions.txt`, plain English, one rule per line |
| Who gets the "needs review" message | `NOTIFY_EMAIL_TO` / `SLACK_WEBHOOK_URL` in `.env` |
| How often it checks | `POLL_INTERVAL_SECONDS` in `.env`, or the Cloud Scheduler schedule |
| Handwritten or poor-quality scans | `CLAUDE_EFFORT=high` in `.env` |
| QuickBooks default expense account | `QBO_EXPENSE_ACCOUNT` in `.env` |
| A vendor's bills land in the wrong QuickBooks category | Correct the category on that vendor's latest bill in QuickBooks; the next bill follows it. To fix it for good, add the vendor to `vendor_accounts.txt`, e.g. `Greenleaf Catering = Meals and Entertainment` |
| Gmail label to import | `LABEL` at the top of the Apps Script |

After any change, run `python -m drive_extractor check`. Every line should say **OK**. After changing `instructions.txt`, try one document: `python -m drive_extractor extract sample.pdf`.

Adding a **new field or document type** is a small code change: see [CUSTOMIZING.md](CUSTOMIZING.md). Any Python developer can make it.

## If something goes wrong

| What you notice | Likely cause | What to do |
|---|---|---|
| Nothing new on the Sheet for a while | The computer or cloud job isn't running, or nothing new arrived | Check that the scheduled job ran (Cloud Run: *Jobs → Executions*). Run `python -m drive_extractor check` |
| Everything going to Needs review with "Failed after 3 attempts" | Claude or Google was briefly unavailable | Usually fixes itself. Move the files back to Inbox (see step 3 above) |
| `check` says Claude credentials were rejected | API key removed or billing problem | Check billing in the Claude Console, or create a new key and put it in `.env` |
| `check` says QuickBooks rejected the refresh token | The QuickBooks connection expired | README → "Send invoices to QuickBooks Online", step 3: get a new token, delete `qbo_token.json` |
| `check` says the inbox folder can't be opened | The folder was un-shared or moved | Share the folder with the service account email again (README step 6) |
| Emails with the label aren't arriving in Inbox | Gmail trigger stopped | Apps Script → *Executions* for errors; run `installTrigger` again |

The log file (`logs/drive_extractor.log`, or Cloud Logging in the cloud) has the details of every run.

## What you own

Everything runs in **your** accounts: the Google Cloud project, Drive folders and Sheet, the Claude API key (billed to you, about $0.03 per one-page document), the QuickBooks app, and the code itself. Nothing depends on the developer's accounts. Any Python developer can maintain it, using the README, this runbook and the tests (`pytest`).

## Monthly check (10 minutes)

- [ ] Run `python -m drive_extractor check`: all OK
- [ ] Skim the Log tab: is the Needs-review share normal for you?
- [ ] Check Claude usage and cost in the Claude Console
- [ ] Clear out Needs review: anything still waiting?
