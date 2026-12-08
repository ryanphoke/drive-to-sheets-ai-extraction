# Running it in Google Cloud (no computer left on)

This runs the extractor as a **Cloud Run job** that **Cloud Scheduler** starts every few
minutes. Each run checks the inbox, processes what's there, and exits. Nothing runs
between polls, and nothing needs to stay on in your office.

It also needs **no key file**: in Cloud Run the job signs in *as* the service account,
so `service-account.json` never leaves your computer. The Claude API key is kept in
Secret Manager rather than in the code or settings.

```mermaid
flowchart LR
    S[Cloud Scheduler<br/>every 5 min] -->|starts| J[Cloud Run job<br/>run --once]
    J --> D[Drive inbox]
    J --> C[Claude API]
    J --> G[Google Sheet]
    K[Secret Manager<br/>Claude key] -.-> J
```

## Before you start

- Finish README steps 1–8 (project, APIs, service account, shared folder and Sheet).
  You don't need the key file (step 4) for the cloud.
- **Billing must be enabled on the project.** Cloud Run and Cloud Scheduler require
  it, even when usage stays inside their free tiers. Go to **Billing** in the console
  and link a billing account.
- Everything below runs in **Cloud Shell**, a terminal in your browser with all the
  tools already installed. Click the **>_** icon at the top right of the Google Cloud
  console.

## 1. Set a few variables

In Cloud Shell, with your project selected:

```bash
PROJECT_ID=$(gcloud config get-value project)
REGION=us-central1
SA=drive-extractor@$PROJECT_ID.iam.gserviceaccount.com   # the service account from README step 3
```

If you named the service account differently, change `SA`.

## 2. Turn on the services

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com
```

## 3. Get the code

```bash
git clone https://github.com/ryanphoke/drive-to-sheets-ai-extraction.git
cd drive-to-sheets-ai-extraction
```

## 4. Store the Claude API key in Secret Manager

The first command asks for the key without showing it on screen:

```bash
read -s -p "Claude API key: " KEY && printf %s "$KEY" | \
  gcloud secrets create anthropic-api-key --data-file=- && unset KEY

gcloud secrets add-iam-policy-binding anthropic-api-key \
  --member="serviceAccount:$SA" --role=roles/secretmanager.secretAccessor
```

## 5. Deploy the job

Use the bare folder and Sheet IDs here (README steps 7 and 8), not full URLs:

```bash
gcloud run jobs deploy drive-extractor \
  --source . \
  --region $REGION \
  --service-account $SA \
  --set-env-vars INBOX_FOLDER_ID=YOUR_FOLDER_ID,SPREADSHEET_ID=YOUR_SHEET_ID,MAX_FILES_PER_RUN=20 \
  --set-secrets ANTHROPIC_API_KEY=anthropic-api-key:latest \
  --task-timeout 10m \
  --max-retries 0
```

The first time, it asks to create an Artifact Registry repository: answer **Y**. The
build takes two or three minutes.

`MAX_FILES_PER_RUN=20` keeps each run to about two minutes, so one run finishes before
the next one starts. A bigger batch is simply worked through over several runs.

## 6. Run it once by hand

Put a sample PDF in the inbox, then:

```bash
gcloud run jobs execute drive-extractor --region $REGION --wait
```

Check the Sheet. To read the job's log, go to **Cloud Run → Jobs → drive-extractor →
Logs** in the console.

## 7. Schedule it every 5 minutes

```bash
gcloud run jobs add-iam-policy-binding drive-extractor --region $REGION \
  --member="serviceAccount:$SA" --role=roles/run.invoker

gcloud scheduler jobs create http drive-extractor-every-5-min \
  --location $REGION \
  --schedule "*/5 * * * *" \
  --uri "https://run.googleapis.com/v2/projects/$PROJECT_ID/locations/$REGION/jobs/drive-extractor:run" \
  --http-method POST \
  --oauth-service-account-email $SA
```

To only run during office hours instead, use a schedule like `"*/5 8-18 * * 1-5"`
(every 5 minutes, 8am–6pm, Monday to Friday) and add `--time-zone "America/New_York"`
or whatever your time zone is.

You can also set the schedule in the console: **Cloud Run → Jobs → drive-extractor →
Triggers → Add scheduler trigger**.

## Notifications in the cloud

Keep the Slack webhook and email password in Secret Manager too:

```bash
printf %s "https://hooks.slack.com/services/..." | gcloud secrets create slack-webhook --data-file=-
gcloud secrets add-iam-policy-binding slack-webhook \
  --member="serviceAccount:$SA" --role=roles/secretmanager.secretAccessor

gcloud run jobs update drive-extractor --region $REGION \
  --update-secrets SLACK_WEBHOOK_URL=slack-webhook:latest
```

Email works the same way: put `SMTP_PASSWORD` in a secret, and set the other `SMTP_*`
and `NOTIFY_EMAIL_TO` values with `--update-env-vars`.

## Day-to-day

| Task | Command |
|---|---|
| Pause polling | `gcloud scheduler jobs pause drive-extractor-every-5-min --location $REGION` |
| Resume | `gcloud scheduler jobs resume drive-extractor-every-5-min --location $REGION` |
| Change a setting | `gcloud run jobs update drive-extractor --region $REGION --update-env-vars CLAUDE_EFFORT=high` |
| Deploy new code | `git pull`, then the step 5 command again |
| Change the Claude key | `printf %s "NEW_KEY" \| gcloud secrets versions add anthropic-api-key --data-file=-` |

## Cost

Cloud Run bills only for the seconds a run is working. A poll that finds nothing
finishes in a few seconds. Cloud Scheduler includes a few free jobs per billing
account. For a small office the Google side usually stays within the free tiers, and
the Claude calls (about 3 cents per one-page document) are most of the cost. Check
current Cloud Run and Cloud Scheduler pricing for your volume.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Deploy fails with a Cloud Build permission error | Give the build account the Cloud Run Builder role: `gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')-compute@developer.gserviceaccount.com --role=roles/run.builder`, then deploy again. |
| `Permission denied on secret` | Re-run the `add-iam-policy-binding` command in step 4 for that secret. |
| Job log says `Cannot open the inbox folder (404)` | The folder isn't shared with the service account, or `INBOX_FOLDER_ID` is wrong. Use the bare ID. |
| Scheduler shows `PERMISSION_DENIED` | Re-run the first command in step 7 (`roles/run.invoker`). |
| A file with a temporary error is retried every run | Each scheduled run starts fresh, so `MAX_ATTEMPTS` doesn't carry over between runs. The file stays in the inbox and is retried until the problem clears. The job log shows the error. |
