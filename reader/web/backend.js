/* The website has no server. Files, pages and words are saved in this browser (IndexedDB),
   and the reading is done by Python running in web workers. */
const MAX_UPLOAD = 200 * 1024 * 1024, MAX_TRIES = 4;
const GONE = 'That document isn’t in the library any more.';

/* ---------------------------------------------------------------- storage */
let opening;
const database = () => opening ??= new Promise((done, fail) => {
  const r = indexedDB.open('afrikaans-reader', 1);
  r.onupgradeneeded = () => {
    const db = r.result;
    db.createObjectStore('documents', {keyPath: 'id'});
    db.createObjectStore('files');                                   // the file as it was added, by document
    db.createObjectStore('images');                                  // [document, page]: a picture of the page
    const pages = db.createObjectStore('pages', {keyPath: ['doc', 'n']});
    pages.createIndex('state', ['doc', 'status']);
    pages.createIndex('status', 'status');
    db.createObjectStore('vocab', {keyPath: 'id', autoIncrement: true}).createIndex('lemma', 'lemma', {unique: true});
  };
  r.onsuccess = () => {
    r.result.onversionchange = () => r.result.close();
    done(r.result);
  };
  r.onerror = () => { opening = null; fail(new Error('This browser won’t let the reader save files here. Private windows often don’t.')); };
});
const get = r => new Promise((done, fail) => { r.onsuccess = () => done(r.result); r.onerror = () => fail(r.error); });

/* Everything `work` does is saved together, or not at all. */
async function tx(stores, mode, work) {
  const t = (await database()).transaction(stores, mode);
  const ended = new Promise((done, fail) => {
    t.oncomplete = done;
    t.onerror = t.onabort = () => fail(t.error?.name === 'QuotaExceededError'
      ? new Error('There is no room left for this. Delete a document you have finished with and try again.')
      : t.error ?? new Error('That could not be saved.'));
  });
  ended.catch(() => {});
  let result;
  try { result = await work(...[stores].flat().map(s => t.objectStore(s))); }
  catch (e) { try { t.abort(); } catch {} if (e instanceof DOMException) await ended; throw e; }
  await ended;
  return result;
}
const ofDoc = id => IDBKeyRange.bound([id], [id, []]);

/* ----------------------------------------------------------------- workers */
class Helper {
  constructor(role) { this.role = role; this.calls = new Map(); this.id = 0; }
  start() {
    const w = this.worker = new Worker(new URL('worker.js' + new URL(import.meta.url).search, import.meta.url), {type: 'module', name: this.role});
    w.onmessage = ({data: {id, result, error, fatal, offline}}) => {
      const c = this.calls.get(id);
      this.calls.delete(id);
      if (error) c?.fail(Object.assign(new Error(error), {offline})); else c?.done(result);
      if (offline) dispatchEvent(new CustomEvent('reader-trouble', {detail: error}));
      if (fatal) this.stop(error, offline);
    };
    w.onerror = e => { e.preventDefault(); console.error(e.message, e.filename, e.lineno); this.stop('The reader could not start. Check your connection and reload the page.', true); };
  }
  stop(why, offline) {     // the next call starts a fresh one
    this.worker?.terminate();
    this.worker = null;
    for (const c of this.calls.values()) c.fail(Object.assign(new Error(why), {offline}));
    this.calls.clear();
  }
  call(name, ...args) {
    if (!this.worker) this.start();
    return new Promise((done, fail) => {
      this.calls.set(++this.id, {done, fail});
      this.worker.postMessage({id: this.id, name, args});
    });
  }
}
const desk = new Helper('desk'), scanner = new Helper('scanner');   // apart, so words can be looked up during a scan

/* ------------------------------------------------------------ reading pages */
let wanted = null;                         // the page on screen goes first
let scanning = false, more = false;
async function nextWaiting() {
  return tx('pages', 'readwrite', async pages => {
    let p = wanted && await get(pages.get(wanted));
    if (p?.status !== 'waiting') p = await get(pages.index('status').get('waiting'));
    if (!p) return null;
    p.tries = (p.tries || 0) + 1;          // so a page that crashes the browser isn't tried for ever
    if (p.tries > MAX_TRIES) Object.assign(p, {status: 'failed', error: 'This page could not be read. It may be too large for this browser.'});
    pages.put(p);
    return p;
  });
}
async function readWaiting() {
  more = true;
  if (scanning) return;
  scanning = true;
  const work = async () => {
    for (let p; (p = await nextWaiting());) {
      if (p.status === 'failed') continue;
      let result;
      try {
        const {doc, file} = await tx(['documents', 'files'], 'readonly', async (docs, files) =>
          ({doc: await get(docs.get(p.doc)), file: await get(files.get(p.doc))}));
        if (!doc) continue;
        result = await scanner.call('read', p.doc, file, doc.kind, p.n, !!p.force, p.turn || 0);
      } catch (e) {
        if (e.offline) {                     // nothing wrong with the page: leave it for next time
          await tx('pages', 'readwrite', pages => { pages.put({...p, tries: 0}); });
          return;
        }
        result = {error: e.message};
      }
      const {image, error, ...read} = result;
      try {
        await tx(['pages', 'images'], 'readwrite', async (pages, images) => {
          if (!await get(pages.getKey([p.doc, p.n]))) return;        // deleted meanwhile
          if (image) images.put(image, [p.doc, p.n]);
          pages.put({doc: p.doc, n: p.n, text: '', words: [], ...read, status: error ? 'failed' : 'done', error: error ?? null});
        });
      } catch (e) {                                                  // no room for the picture, say
        await tx('pages', 'readwrite', pages => { pages.put({...p, status: 'failed', error: e.message}); });
      }
    }
  };
  // Only one tab reads at a time; another takes over if that one is closed.
  try {
    while (more) {
      more = false;
      await (navigator.locks ? navigator.locks.request('afrikaans-reader-scan', work) : work());
    }
  }
  catch (e) { console.error(e); }
  finally { scanning = false; }
}

/* ---------------------------------------------------------------- requests */
async function documents() {
  return tx(['documents', 'pages'], 'readonly', async (docs, pages) => {
    const all = await get(docs.getAll());
    all.sort((a, b) => b.created - a.created);
    return Promise.all(all.map(async d => {
      const count = s => get(pages.index('state').count([d.id, s]));
      const [waiting, failed, first] = await Promise.all([count('waiting'), count('failed'), d.kind === 'text' && get(pages.get([d.id, 0]))]);
      return {...d, waiting, failed, opening: first ? first.text.slice(0, 160) : ''};
    }));
  });
}
async function document_(id) {
  const d = (await documents()).find(d => d.id === id);
  if (!d) throw new Error(GONE);
  return d;
}
async function add(title, kind, file, pageList) {
  const id = crypto.randomUUID().replaceAll('-', '').slice(0, 12);
  await tx(['documents', 'files', 'pages'], 'readwrite', (docs, files, pages) => {
    docs.add({id, title, kind, created: Date.now(), last_page: 0, pages: pageList.length});
    if (file) files.add(file, id);
    pageList.forEach((text, n) => pages.add(text == null ? {doc: id, n, status: 'waiting', text: '', words: []}
      : {doc: id, n, status: 'done', origin: 'text', error: null, text, words: []}));
  });
  navigator.storage?.persist?.().catch(() => {});       // ask the browser not to clear this to save space
  if (file) readWaiting();
  return document_(id);
}
async function upload(file) {
  if (file.size > MAX_UPLOAD) throw new Error('That file is over 200 MB. Split it and add the parts separately.');
  // A copy, because the browser may lose a file that is moved or changed on disk.
  const copy = new Blob([await file.arrayBuffer()], {type: file.type});
  const r = await scanner.call('open', copy, file.name);
  return r.kind === 'text' ? add(r.title, 'text', null, r.pages) : add(r.title, r.kind, copy, Array(r.pages).fill(null));
}
async function paste({title, text}) {
  const pages = await desk.call('paste', text);
  return add(title.trim() || pages[0].split('\n')[0].slice(0, 60), 'text', null, pages);
}
async function page(id, n) {
  wanted = [id, n];
  const p = await tx(['documents', 'pages', 'images'], 'readwrite', async (docs, pages, images) => {
    const [d, p, image] = await Promise.all([get(docs.get(id)), get(pages.get([id, n])), get(images.getKey([id, n]))]);
    if (!d || !p) throw new Error(GONE);
    if (d.last_page !== n) docs.put({...d, last_page: n});
    return {...p, has_image: !!image};
  });
  return {...p, tokens: p.text ? await desk.call('analyse', p.text) : []};
}
async function fix(id, n, body) {
  const p = await tx('pages', 'readonly', pages => get(pages.get([id, n])));
  if (!p) throw new Error(GONE);
  const fixed = await desk.call('fix', p.text, p.words, body.start, body.end, body.was, body.text);
  await tx('pages', 'readwrite', async pages => {
    const now = await get(pages.get([id, n]));
    if (now?.text !== p.text) throw new Error('The page has changed since you opened it. Reload it and try again.');
    pages.put({...now, ...fixed, edited: true});
  });
  return page(id, n);
}
const changeDoc = (id, change) => tx('documents', 'readwrite', async docs => {
  const d = await get(docs.get(id));
  if (!d) throw new Error(GONE);
  docs.put({...d, ...change});
});
const vocab = () => tx(['vocab', 'documents'], 'readonly', async (words, docs) => {
  const titles = new Map((await get(docs.getAll())).map(d => [d.id, d.title]));
  return (await get(words.getAll())).reverse().map(w => ({...w, document: titles.get(w.document_id) ?? null}));
});

const routes = [
  ['GET', /^documents$/, documents],
  ['POST', /^documents$/, (_, {file}) => upload(file)],
  ['POST', /^texts$/, (_, {json}) => paste(json)],
  ['POST', /^sample$/, async () => { const s = await desk.call('sample'); return add(s.title, 'text', null, s.pages); }],
  ['GET', /^documents\/(\w+)$/, ([id]) => document_(id)],
  ['PATCH', /^documents\/(\w+)$/, ([id], {json}) => changeDoc(id, {title: json.title.trim().slice(0, 200)})],
  ['DELETE', /^documents\/(\w+)$/, async ([id]) => {
    await tx(['documents', 'files', 'pages', 'images'], 'readwrite', (docs, files, pages, images) => {
      docs.delete(id); files.delete(id); pages.delete(ofDoc(id)); images.delete(ofDoc(id));
    });
  }],
  ['GET', /^documents\/(\w+)\/pages\/(\d+)$/, ([id, n]) => page(id, +n)],
  ['POST', /^documents\/(\w+)\/pages\/(\d+)\/scan$/, async ([id, n], _, query) => {
    await tx('pages', 'readwrite', async pages => {
      const p = await get(pages.get([id, +n]));
      if (!p) throw new Error(GONE);
      pages.put({...p, status: 'waiting', force: true, turn: +query.get('turn') || 0, tries: 0});
    });
    wanted = [id, +n];
    readWaiting();
  }],
  ['POST', /^documents\/(\w+)\/pages\/(\d+)\/fix$/, ([id, n], {json}) => fix(id, +n, json)],
  ['GET', /^word$/, (_, __, query) => desk.call('word', query.get('q'), query.get('upos'))],
  ['GET', /^sources$/, () => desk.call('sources')],
  ['GET', /^vocab$/, vocab],
  ['GET', /^vocab\/anki$/, async () => desk.call('anki', await vocab())],
  ['POST', /^vocab$/, (_, {json}) => tx('vocab', 'readwrite', async words => {
    const old = await get(words.index('lemma').get(json.lemma));
    words.put(old ? {...old, ...json} : {...json, created: Date.now()});
  })],
  ['PATCH', /^vocab\/(\d+)$/, ([id], {json}) => tx('vocab', 'readwrite', async words => {
    const w = await get(words.get(+id));
    if (w) words.put({...w, gloss: json.gloss});
  })],
  ['DELETE', /^vocab\/(\d+)$/, ([id]) => tx('vocab', 'readwrite', words => { words.delete(+id); })],
];
export async function request(path, opt = {}) {
  const [name, query] = path.split('?');
  for (const [method, pattern, run] of routes) {
    const m = method === (opt.method || 'GET') && name.match(pattern);
    if (m) return run(m.slice(1), opt, new URLSearchParams(query));
  }
  throw new Error('That address doesn’t exist.');
}

const urls = new Map();     // pictures lately shown
export async function picture(img, doc, n, version) {
  const key = `${doc}/${n}/${version}`;
  if (!urls.has(key)) {
    const blob = await tx('images', 'readonly', images => get(images.get([doc, n]))).catch(() => null);
    if (!blob) return;
    if (!urls.has(key)) urls.set(key, URL.createObjectURL(blob));
    if (urls.size > 60) { const [old, url] = urls.entries().next().value; urls.delete(old); setTimeout(() => URL.revokeObjectURL(url), 10000); }
  }
  img.src = urls.get(key);
}
export const notices = 'LICENCES.txt';
export const where = 'Your files and saved words are kept in this browser, on this device. They are never uploaded, so nobody else can see them. Clearing this site’s data in your browser deletes them.';

desk.call('ready').catch(() => {});    // start loading the dictionaries now
addEventListener('online', readWaiting);
readWaiting();                         // and finish pages left over from last time
