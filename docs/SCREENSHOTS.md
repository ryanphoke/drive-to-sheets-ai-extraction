# Screenshot checklist

Every image in the README is a labelled placeholder in `docs/images/`. Take the real
screenshot while you do each setup step, save it under the **same file name**, and the
README picks it up. (`python scripts/make_placeholder_images.py` recreates any missing
placeholder and never overwrites a real screenshot.)

## Tips

- Browser zoom 100%, window about 1400px wide. Crop to the part that matters.
- **Blur or crop out**: the service account key contents, the API key, your own email,
  and project numbers. The service account email is fine to show if the project is a
  throwaway demo; otherwise blur the part before `@`.
- Use a fresh project called `drive-extractor` so the names match the README.
- PNG format.

## Setup guide (steps 1-10)

| File | What to capture |
|---|---|
| `01-create-project.png` | Google Cloud console, **New Project** form with the name `drive-extractor` filled in |
| `02-enable-apis.png` | Google Drive API page in the API Library showing **API Enabled** (optionally side by side with Sheets API) |
| `03-create-service-account.png` | **Create service account** form, name `drive-extractor`, before clicking *Create and continue* |
| `04-create-key.png` | Service account **Keys** tab with the *Create private key* dialog and **JSON** selected |
| `05-drive-folders.png` | Drive showing `Document Inbox` with `Processed` and `Needs review` inside |
| `06-share-folder.png` | Drive **Share** dialog with the service account email added as **Editor**, *Notify people* unticked |
| `07-folder-id.png` | Address bar of the open folder with the ID highlighted (draw a box in any image editor) |
| `08-share-sheet.png` | Google Sheets **Share** dialog with the service account email as **Editor** |
| `10-check-output.png` | Terminal after `python -m drive_extractor check` with every line `[ OK ]` |

## Results (the portfolio shots)

Upload everything in `samples/` to the inbox first.

| File | What to capture |
|---|---|
| `before-drive-inbox.png` | **Before running**: the inbox in Drive list view with all 10 sample files |
| `terminal-run.png` | Terminal while `python -m drive_extractor run --once` processes them |
| `after-sheet-invoices.png` | **After**: the Invoices tab with both invoices. Widen columns so the values are readable. (Optional: also shoot the Intake Forms and Letters tabs.) |
| `after-needs-review.png` | The **Needs review** folder with its 4 files |
| `after-log-tab.png` | The **Log** tab with the Reason column visible, ideally filtered to `needs_review` |

For a before/after pair that tells the story at a glance, take `before-drive-inbox.png`
and `after-sheet-invoices.png` at the same size.

## Demo GIF (`demo.gif`)

The single most effective portfolio asset. Aim for 15–30 seconds and under 8 MB, so
GitHub shows it inline.

1. Arrange Drive and the Sheet side by side, or plan to switch tabs.
2. Record with [ScreenToGif](https://www.screentogif.com/) (free, Windows) at 10–15 fps.
3. Show: dragging the sample PDFs into the inbox → running
   `python -m drive_extractor run --once` (speed this part up in the editor) → the
   Invoices tab filling in → the Needs review folder.
4. Save it as `docs/images/demo.gif` and replace the `<!-- Demo GIF ... -->` comment near
   the top of the README with the image line inside it.

## GitHub social preview

**Settings → General → Social preview → Edit**: upload a 1280×640 image, for example
`after-sheet-invoices.png` on a plain background with the project title. It's the
picture shown when the repo link is shared on Upwork, LinkedIn or Slack.
