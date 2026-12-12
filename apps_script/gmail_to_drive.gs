/**
 * Email intake for drive_extractor.
 *
 * Saves PDF attachments from Gmail into the Drive inbox folder that drive_extractor
 * watches. From there they go through the same pipeline as files dropped into Drive:
 * extraction, validation, duplicate checks, the Sheet, and QuickBooks if it's turned on.
 *
 * It runs inside your own Google account as an Apps Script project (script.google.com),
 * so there are no API keys, no OAuth app and no server. Setup: README, "Email intake".
 *
 * Which emails: every message with the Gmail label LABEL. Point a Gmail filter at it,
 * for example "to: you+invoices@gmail.com -> apply label Invoices", and forward or
 * send invoices to that address.
 *
 * Each message is imported once. Imported message IDs are remembered for
 * FORGET_AFTER_DAYS, and each finished thread gets DONE_LABEL so you can see what was
 * picked up. If a run stops part-way, the next run carries on where it left off; a
 * PDF saved twice anyway is caught by drive_extractor's duplicate check.
 */

const CONFIG = {
  INBOX_FOLDER_ID: 'PASTE_THE_INBOX_FOLDER_URL_OR_ID',
  LABEL: 'Invoices',
  DONE_LABEL: 'Invoices/Saved to Drive',
  MAX_THREADS_PER_RUN: 25,
  MAX_RUN_MS: 4.5 * 60 * 1000, // Apps Script stops a run at 6 minutes
  FORGET_AFTER_DAYS: 90,
  RUN_EVERY_MINUTES: 5,
};

const SAVED_KEY = 'savedMessages';

/** Run this from the editor once to test, then run installTrigger. */
function importInvoiceEmails() {
  return importAttachments_(function () { return Date.now(); });
}

/** Runs importInvoiceEmails every RUN_EVERY_MINUTES minutes. Safe to run more than once. */
function installTrigger() {
  ScriptApp.getProjectTriggers()
    .filter(function (t) { return t.getHandlerFunction() === 'importInvoiceEmails'; })
    .forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('importInvoiceEmails').timeBased().everyMinutes(CONFIG.RUN_EVERY_MINUTES).create();
  console.log('importInvoiceEmails will run every ' + CONFIG.RUN_EVERY_MINUTES + ' minutes.');
}

function importAttachments_(clock) {
  const summary = { threads: 0, messages: 0, saved: [], withoutPdf: 0, stoppedEarly: false };
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) {
    console.log('The previous run is still going; skipping this one.');
    return summary;
  }
  try {
    const started = clock();
    const folder = DriveApp.getFolderById(folderId_(CONFIG.INBOX_FOLDER_ID));
    const label = GmailApp.getUserLabelByName(CONFIG.LABEL);
    if (!label) {
      throw new Error('There is no Gmail label named "' + CONFIG.LABEL + '". Create it, or change CONFIG.LABEL.');
    }
    const done = GmailApp.getUserLabelByName(CONFIG.DONE_LABEL) || GmailApp.createLabel(CONFIG.DONE_LABEL);
    const props = PropertiesService.getScriptProperties();
    const saved = forgetOld_(JSON.parse(props.getProperty(SAVED_KEY) || '{}'), clock());

    const query = 'label:' + searchName_(CONFIG.LABEL) + ' -label:' + searchName_(CONFIG.DONE_LABEL);
    const threads = GmailApp.search(query, 0, CONFIG.MAX_THREADS_PER_RUN);
    for (let t = 0; t < threads.length; t++) {
      if (clock() - started > CONFIG.MAX_RUN_MS) {
        summary.stoppedEarly = true;
        break;
      }
      const messages = threads[t].getMessages();
      for (let m = 0; m < messages.length; m++) {
        const message = messages[m];
        const id = message.getId();
        if (saved[id]) continue;
        const pdfs = message.getAttachments({ includeInlineImages: false, includeAttachments: true }).filter(isPdf_);
        if (pdfs.length === 0) summary.withoutPdf++;
        pdfs.forEach(function (attachment, i) {
          const name = attachment.getName() || ('attachment-' + id + '-' + (i + 1) + '.pdf');
          const file = folder.createFile(attachment.copyBlob().setName(name));
          file.setDescription('Emailed by ' + message.getFrom() + ' on ' + message.getDate().toISOString() +
                              ': "' + message.getSubject() + '" (Gmail message ' + id + ')');
          summary.saved.push(name);
        });
        // Remember the message straight away, so a run that is stopped later never saves it again.
        saved[id] = new Date(clock()).toISOString();
        props.setProperty(SAVED_KEY, JSON.stringify(saved));
        summary.messages++;
      }
      threads[t].addLabel(done);
      summary.threads++;
    }
  } finally {
    lock.releaseLock();
  }
  console.log('Saved ' + summary.saved.length + ' PDF(s) from ' + summary.messages + ' message(s)' +
              (summary.withoutPdf ? '; ' + summary.withoutPdf + ' message(s) had no PDF' : '') +
              (summary.stoppedEarly ? '; out of time, the rest wait for the next run' : '') + '.');
  return summary;
}

function isPdf_(attachment) {
  return attachment.getContentType() === 'application/pdf' || /\.pdf$/i.test(attachment.getName() || '');
}

/** Gmail search writes label names in lower case with spaces and slashes as dashes. */
function searchName_(labelName) {
  return labelName.toLowerCase().replace(/[\s\/]+/g, '-');
}

/** Accept a folder URL as well as a bare ID. */
/** Accepts a folder URL, or an ID with anything after it (such as "?usp=sharing") dropped. */
function folderId_(value) {
  const text = String(value).trim();
  const match = text.match(/\/folders\/([A-Za-z0-9_-]+)/) || text.match(/[?&]id=([A-Za-z0-9_-]+)/) ||
                text.match(/^([A-Za-z0-9_-]+)/);
  return match ? match[1] : text;
}

function forgetOld_(saved, nowMs) {
  const cutoff = nowMs - CONFIG.FORGET_AFTER_DAYS * 24 * 3600 * 1000;
  Object.keys(saved).forEach(function (id) {
    if (Date.parse(saved[id]) < cutoff) delete saved[id];
  });
  return saved;
}
