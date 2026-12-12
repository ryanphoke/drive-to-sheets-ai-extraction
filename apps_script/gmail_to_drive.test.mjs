// Tests for gmail_to_drive.gs with Gmail, Drive and the script services faked.
// Run: node --test apps_script/gmail_to_drive.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const SOURCE = readFileSync(new URL('./gmail_to_drive.gs', import.meta.url), 'utf8');
const NOW = Date.parse('2026-12-10T15:00:00Z');

function pdf(name) { return { name, type: 'application/pdf' }; }

function world({ labels = ['Invoices'], threads = [] } = {}) {
  const state = { labels: new Set(labels), files: [], props: {}, failCreateOn: null, searches: [] };
  let nextFile = 0;

  const makeThread = (spec) => {
    const thread = {
      labels: new Set(spec.labels || ['Invoices']),
      messages: spec.messages.map((m) => ({
        getId: () => m.id,
        getFrom: () => m.from || 'Billing <billing@vendor.example>',
        getDate: () => new Date(m.date || '2026-12-09T10:00:00Z'),
        getSubject: () => m.subject || 'Invoice',
        getAttachments: (opts) => {
          assert.equal(JSON.stringify(opts), '{"includeInlineImages":false,"includeAttachments":true}');
          return (m.attachments || []).map((a) => ({
            getName: () => a.name,
            getContentType: () => a.type,
            copyBlob: () => ({ name: a.name, setName(n) { this.name = n; return this; } }),
          }));
        },
      })),
      getMessages() { return this.messages; },
      addLabel(label) { this.labels.add(label.name); },
    };
    return thread;
  };
  state.threads = threads.map(makeThread);
  state.addThread = (spec) => state.threads.push(makeThread(spec));

  const label = (name) => ({ name, getName: () => name });
  const context = {
    console: { log: (msg) => { state.lastLog = msg; } },
    Date, JSON, Object, String, Error,
    GmailApp: {
      getUserLabelByName: (name) => (state.labels.has(name) ? label(name) : null),
      createLabel: (name) => { state.labels.add(name); return label(name); },
      search: (query, start, max) => {
        state.searches.push(query);
        assert.equal(query, 'label:invoices -label:invoices-saved-to-drive');
        // A thread matches while it has the label and a message not yet marked done;
        // here: while it lacks the done label, or got a new message since.
        return state.threads
          .filter((t) => t.labels.has('Invoices') && (!t.labels.has('Invoices/Saved to Drive') || t.newMessage))
          .slice(start, start + max);
      },
    },
    DriveApp: {
      getFolderById: (id) => {
        assert.equal(id, '1InboxFolderId');
        return {
          createFile: (blob) => {
            if (state.failCreateOn === blob.name) throw new Error('Drive is having a bad day');
            if (state.onCreate) state.onCreate();
            const file = { id: `f${++nextFile}`, name: blob.name, setDescription(d) { this.description = d; } };
            state.files.push(file);
            return file;
          },
        };
      },
    },
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (k in state.props ? state.props[k] : null),
        setProperty: (k, v) => { state.props[k] = v; },
      }),
    },
    LockService: { getScriptLock: () => ({ tryLock: () => !state.locked, releaseLock: () => {} }) },
  };
  vm.createContext(context);
  vm.runInContext(SOURCE + "\nCONFIG.INBOX_FOLDER_ID = 'https://drive.google.com/drive/folders/1InboxFolderId?usp=sharing';", context);
  state.run = (clock = () => NOW) => context.importAttachments_(clock);
  state.context = context;
  return state;
}

test('saves only PDF attachments, describes where each came from, and labels the thread', () => {
  const w = world({ threads: [{ messages: [
    { id: 'm1', subject: 'Invoice INV-20417', attachments: [pdf('INV-20417.pdf'), { name: 'logo.png', type: 'image/png' }] },
    { id: 'm2', attachments: [{ name: 'scan.PDF', type: 'application/octet-stream' }] },
  ] }] });

  const summary = w.run();

  assert.deepEqual(w.files.map((f) => f.name), ['INV-20417.pdf', 'scan.PDF']);
  assert.match(w.files[0].description, /^Emailed by Billing <billing@vendor.example> on 2026-12-09T10:00:00.000Z: "Invoice INV-20417" \(Gmail message m1\)$/);
  assert.ok(w.threads[0].labels.has('Invoices/Saved to Drive'));
  assert.ok(w.labels.has('Invoices/Saved to Drive'), 'done label created');
  assert.equal(summary.messages, 2);
  assert.match(w.lastLog, /Saved 2 PDF\(s\) from 2 message\(s\)/);
});

test('a second run saves nothing new', () => {
  const w = world({ threads: [{ messages: [{ id: 'm1', attachments: [pdf('a.pdf')] }] }] });
  w.run();
  w.threads[0].newMessage = true; // even if the thread shows up in the search again
  w.run();
  assert.equal(w.files.length, 1);
});

test('a reply with a new invoice in an already imported thread is picked up', () => {
  const w = world({ threads: [{ messages: [{ id: 'm1', attachments: [pdf('a.pdf')] }] }] });
  w.run();
  const thread = w.threads[0];
  thread.messages.push({ ...thread.messages[0], getId: () => 'm2', getAttachments: () => [
    { getName: () => 'b.pdf', getContentType: () => 'application/pdf', copyBlob: () => ({ name: 'b.pdf', setName(n) { this.name = n; return this; } }) },
  ] });
  thread.newMessage = true;

  w.run();

  assert.deepEqual(w.files.map((f) => f.name), ['a.pdf', 'b.pdf']);
});

test('a run that fails part-way continues on the next run without saving anything twice', () => {
  const w = world({ threads: [{ messages: [
    { id: 'm1', attachments: [pdf('first.pdf')] },
    { id: 'm2', attachments: [pdf('second.pdf')] },
  ] }] });
  w.failCreateOn = 'second.pdf';

  assert.throws(() => w.run(), /bad day/);
  assert.deepEqual(w.files.map((f) => f.name), ['first.pdf']);
  assert.ok(!w.threads[0].labels.has('Invoices/Saved to Drive'), 'thread not marked done yet');

  w.failCreateOn = null;
  w.run();

  assert.deepEqual(w.files.map((f) => f.name), ['first.pdf', 'second.pdf']);
  assert.ok(w.threads[0].labels.has('Invoices/Saved to Drive'));
});

test('messages without a PDF are counted, remembered and not retried', () => {
  const w = world({ threads: [{ messages: [{ id: 'm1', attachments: [{ name: 'photo.jpg', type: 'image/jpeg' }] }] }] });
  const first = w.run();
  assert.equal(first.withoutPdf, 1);
  assert.match(w.lastLog, /1 message\(s\) had no PDF/);
  w.threads[0].newMessage = true;
  assert.equal(w.run().withoutPdf, 0);
});

test('an unnamed attachment gets a name', () => {
  const w = world({ threads: [{ messages: [{ id: 'm9', attachments: [{ name: '', type: 'application/pdf' }] }] }] });
  w.run();
  assert.deepEqual(w.files.map((f) => f.name), ['attachment-m9-1.pdf']);
});

test('stops before the Apps Script time limit and leaves the rest for the next run', () => {
  const w = world({ threads: [
    { messages: [{ id: 'm1', attachments: [pdf('one.pdf')] }] },
    { messages: [{ id: 'm2', attachments: [pdf('two.pdf')] }] },
  ] });
  let t = NOW;
  w.onCreate = () => { t += 5 * 60 * 1000; }; // saving the first PDF takes 5 minutes

  const summary = w.run(() => t);

  assert.equal(summary.stoppedEarly, true);
  assert.deepEqual(w.files.map((f) => f.name), ['one.pdf']);
  w.onCreate = null;
  w.run();
  assert.deepEqual(w.files.map((f) => f.name), ['one.pdf', 'two.pdf']);
});

test('remembered message IDs are forgotten after FORGET_AFTER_DAYS', () => {
  const w = world();
  w.props.savedMessages = JSON.stringify({ old: '2026-08-01T00:00:00.000Z', recent: '2026-12-01T00:00:00.000Z' });
  w.addThread({ messages: [{ id: 'm1', attachments: [pdf('a.pdf')] }] });
  w.run();
  assert.deepEqual(Object.keys(JSON.parse(w.props.savedMessages)).sort(), ['m1', 'recent']);
});

test('a missing label is reported clearly', () => {
  const w = world({ labels: [] });
  assert.throws(() => w.run(), /There is no Gmail label named "Invoices"/);
});

test('overlapping runs do not both import', () => {
  const w = world({ threads: [{ messages: [{ id: 'm1', attachments: [pdf('a.pdf')] }] }] });
  w.locked = true;
  w.run();
  assert.equal(w.files.length, 0);
  assert.match(w.lastLog, /still going/);
});

test('label names are converted to Gmail search syntax', () => {
  const w = world();
  assert.equal(w.context.searchName_('Invoices/Saved to Drive'), 'invoices-saved-to-drive');
  assert.equal(w.context.folderId_('1AbC_d-9'), '1AbC_d-9');
});

test('folder IDs are taken from URLs and pasted IDs with extra text', () => {
  const w = world();
  const id = '1x7BnfHzOw4PVQJ2ougWrEP_Nh_iKy4AY';
  for (const pasted of [
    id,
    ` ${id} `,
    `${id}?dmr=1&ec=wgc-drive-globalnav-goto`,
    `https://drive.google.com/drive/folders/${id}?usp=sharing`,
    `https://drive.google.com/drive/u/0/folders/${id}`,
    `https://drive.google.com/open?id=${id}`,
  ]) {
    assert.equal(w.context.folderId_(pasted), id, pasted);
  }
});
