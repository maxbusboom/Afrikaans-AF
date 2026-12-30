import {request as api, picture, where, notices} from './backend.js';

const $ = (s, el = document) => el.querySelector(s);
const main = $('#main'), panel = $('#panel'), toast = $('#toast');
const POS = {NOUN: 'noun', PROPN: 'name', VERB: 'verb', AUX: 'helping verb', ADJ: 'adjective', ADV: 'adverb', PRON: 'pronoun',
  DET: 'article or determiner', ADP: 'preposition', CCONJ: 'conjunction', SCONJ: 'conjunction', NUM: 'number', PART: 'particle', INTJ: 'interjection'};
const TINT = {NOUN: 'noun', PROPN: 'noun', VERB: 'verb', AUX: 'verb', ADJ: 'adj', ADV: 'adv'};
const SOURCE = {wiktionary: 'Wiktionary', freedict: 'FreeDict', translations: 'Wiktionary translations', dsfsi: 'DSFSI subject glossaries'};
const prefs = {view: 'page', colour: 'pos', size: 20, ...JSON.parse(localStorage.getItem('prefs') || '{}')};
const savePrefs = () => localStorage.setItem('prefs', JSON.stringify(prefs));

/* h('p', {class: 'x', onclick: f}, 'text', node): text is always text, never markup */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...real(kids));
  return el;
}
const real = kids => kids.flat(9).filter(k => k != null && k !== false && k !== '');
const fill = (el, ...kids) => el.replaceChildren(...real(kids));

let toastTimer;
function say(msg, stay) { toast.textContent = msg; clearTimeout(toastTimer); if (!stay) toastTimer = setTimeout(() => toast.textContent = '', 5000); }
addEventListener('reader-trouble', e => say(e.detail));
/* A picture of a page, which may arrive later. */
const pageImage = (attrs, doc, n, version) => { const img = h('img', attrs); picture(img, doc, n, version); return img; };
const attempt = f => async (...a) => { try { return await f(...a); } catch (e) { say(e.message); } };

/* ---------------------------------------------------------------- library */
let ticket = 0;   // goes up on every navigation, so late answers to old pages are dropped

async function library() {
  const mine = ticket;
  const docs = await api('documents');
  if (mine !== ticket) return;
  const file = h('input', {type: 'file', multiple: true, hidden: true, accept: '.pdf,.txt,.md,image/*', onchange: e => upload([...e.target.files])});
  const camera = h('input', {type: 'file', hidden: true, accept: 'image/*', capture: 'environment', onchange: e => upload([...e.target.files])});
  const paste = h('form', {id: 'paste', hidden: true, onsubmit: attempt(async e => {
      e.preventDefault();
      const d = await api('texts', {method: 'POST', json: {title: '', text: $('textarea', paste).value}});
      location.hash = '#/read/' + d.id;
    })},
    h('label', {for: 'pasted'}, 'Afrikaans text'), h('textarea', {id: 'pasted', lang: 'af', required: true}),
    h('div', {class: 'row'}, h('button', {class: 'main'}, 'Read this text')));
  const drop = h('section', {class: 'drop',
      ondragover: e => { e.preventDefault(); drop.classList.add('over'); },
      ondragleave: () => drop.classList.remove('over'),
      ondrop: e => { e.preventDefault(); drop.classList.remove('over'); upload([...e.dataTransfer.files]); }},
    h('h1', {}, 'Read something in Afrikaans'),
    h('p', {}, 'Add a scan, a photo of a page or a PDF. Every word becomes something you can look up, and long words are taken apart for you.'),
    h('div', {class: 'row'},
      h('button', {class: 'main', onclick: () => file.click()}, 'Choose files'),
      matchMedia('(pointer: coarse)').matches && h('button', {onclick: () => camera.click()}, 'Take a photo'),
      h('button', {onclick: () => { paste.hidden = !paste.hidden; if (!paste.hidden) $('textarea', paste).focus(); }}, 'Paste text'),
      !docs.length && h('button', {onclick: attempt(async () => { location.hash = '#/read/' + (await api('sample', {method: 'POST'})).id; })}, 'Try a sample')),
    h('p', {class: 'small kept'}, where),
    file, camera, paste);
  fill(main, h('div', {class: 'wrap'}, drop,
    docs.length > 0 && h('ul', {class: 'docs'}, docs.map(d => h('li', {},
      h('a', {class: 'open', href: `#/read/${d.id}/${d.last_page + 1}`},
        d.kind === 'text' ? h('span', {class: 'thumb', 'aria-hidden': 'true'}, d.opening)
          : pageImage({class: 'thumb', alt: '', loading: 'lazy'}, d.id, 0, d.waiting),
        h('span', {}, h('strong', {}, d.title), h('span', {class: 'small'}, status(d)))),
      h('button', {class: 'plain', 'aria-label': 'Rename ' + d.title, onclick: attempt(async () => {
        const t = prompt('Name', d.title);
        if (t?.trim()) { await api('documents/' + d.id, {method: 'PATCH', json: {title: t}}); library(); }
      })}, 'Rename'),
      h('button', {class: 'plain danger', 'aria-label': 'Delete ' + d.title, onclick: attempt(async () => {
        if (confirm(`Delete “${d.title}”? Words you saved from it stay in My words.`)) {
          await api('documents/' + d.id, {method: 'DELETE'}); library();
        }
      })}, 'Delete'))))));
  if (docs.some(d => d.waiting)) setTimeout(() => mine === ticket && paste.hidden && attempt(library)(), 2000);
}
function status(d) {
  const pages = d.pages === 1 ? '1 page' : d.pages + ' pages';
  if (d.waiting) return `${pages}, reading (${d.pages - d.waiting} done)`;
  return d.failed ? `${pages}, ${d.failed} could not be read` : pages;
}
async function upload(files) {
  let last;
  for (const f of files) {
    say(`Adding ${f.name}…`, true);
    try { last = await api('documents', {method: 'POST', file: f}); say(`Added ${last.title}`); }
    catch (e) { say(`${f.name}: ${e.message}`); }
  }
  if (last && files.length === 1) location.hash = '#/read/' + last.id;
  else library();
}

/* ----------------------------------------------------------------- reader */
let open = null;  // {doc, page, n, selected}

async function read(id, n) {
  const mine = ticket;
  const doc = await api('documents/' + id);
  n = Math.min(Math.max(n, 1), doc.pages);
  const page = await api(`documents/${id}/pages/${n - 1}`);
  if (mine !== ticket) return;
  open = {doc, page, n, selected: null};
  document.title = doc.title;
  drawPage();
  if (page.status === 'waiting') wait(mine, id, n);
}
function wait(mine, id, n) {
  setTimeout(attempt(async () => {
    if (mine !== ticket) return;
    const page = await api(`documents/${id}/pages/${n - 1}`);
    if (mine !== ticket) return;
    if (page.status === 'waiting') return wait(mine, id, n);
    open.page = page;
    drawPage();
  }), 1000);
}

function drawPage() {
  const {doc, page, n} = open;
  const picture = page.has_image && page.words.length > 0;
  const view = picture ? prefs.view : 'text';
  const go = to => { location.hash = `#/read/${doc.id}/${to}`; };
  const set = (k, v) => { prefs[k] = v; savePrefs(); drawPage(); };
  const top = main.scrollTop;
  const tools = h('div', {class: 'tools'},
    h('h1', {title: doc.title}, doc.title),
    doc.pages > 1 && h('span', {class: 'pager'},
      h('button', {'aria-label': 'Previous page', disabled: n <= 1, onclick: () => go(n - 1)}, '‹'),
      h('span', {}, `${n} of ${doc.pages}`),
      h('button', {'aria-label': 'Next page', disabled: n >= doc.pages, onclick: () => go(n + 1)}, '›')),
    picture && h('span', {class: 'switch', role: 'group', 'aria-label': 'View'},
      h('button', {'aria-pressed': String(view === 'page'), onclick: () => set('view', 'page')}, 'Page'),
      h('button', {'aria-pressed': String(view === 'text'), onclick: () => set('view', 'text')}, 'Text')),
    h('label', {class: 'sr', for: 'colour'}, 'Mark words'),
    h('select', {id: 'colour', onchange: e => set('colour', e.target.value)},
      [['pos', 'Parts of speech'], ['built', 'Compounds and unknowns'], ['off', 'No marking']].map(([v, t]) =>
        h('option', {value: v, selected: prefs.colour === v}, t))),
    view === 'text' && h('span', {class: 'row'},
      h('button', {'aria-label': 'Smaller text', disabled: prefs.size <= 14, onclick: () => set('size', prefs.size - 2)}, 'A−'),
      h('button', {'aria-label': 'Larger text', disabled: prefs.size >= 36, onclick: () => set('size', prefs.size + 2)}, 'A+')),
    doc.kind !== 'text' && page.status !== 'waiting' && h('select', {'aria-label': 'Scan this page again', onchange: attempt(async e => {
        const mine = ticket;
        await api(`documents/${doc.id}/pages/${n - 1}/scan?turn=${e.target.value}`, {method: 'POST'});
        open.page = {...page, status: 'waiting'}; open.scans = Date.now();
        drawPage(); wait(mine, doc.id, n);
      })},
      h('option', {value: '', selected: true, disabled: true}, 'Scan again…'),
      h('option', {value: '0'}, 'As it is'), h('option', {value: '90'}, 'Turned right'),
      h('option', {value: '270'}, 'Turned left'), h('option', {value: '180'}, 'Upside down')));

  let body;
  if (page.status === 'waiting') body = h('div', {class: 'notice'}, h('h2', {}, 'Reading this page'), h('p', {}, 'This usually takes a few seconds.'));
  else if (page.status === 'failed') body = h('div', {class: 'notice'}, h('h2', {}, 'This page could not be read'), h('p', {}, page.error));
  else if (!page.text) body = [h('p', {class: 'key small'}, page.has_image ? 'No words on this page. If you can see some, choose “Scan again”.' : 'This page is empty.'),
    page.has_image && h('div', {class: 'scan'}, shownPage('The page'))];
  else body = view === 'page' ? scanView() : textView();
  const key = prefs.colour !== 'off' && page.text && h('div', {class: 'key small'},
    prefs.colour === 'pos'
      ? [['noun', 'noun'], ['verb', 'verb'], ['adj', 'adjective'], ['adv', 'adverb']].map(([c, t]) => swatch(`rgb(var(--${c}) / .55)`, t))
      : [swatch('var(--seam)', 'built from parts'), swatch('var(--bad)', 'not recognised')]);
  fill(main, tools, key, body);
  main.scrollTop = top;
  $('.text')?.style.setProperty('font-size', prefs.size + 'px');
  if (open.selected != null) mark(open.selected);
}
function swatch(colour, text) { const s = h('span', {}, text); s.style.setProperty('--c', colour); return s; }
const shownPage = alt => pageImage({alt}, open.doc.id, open.n - 1, `${open.page.text.length}-${open.page.origin}-${open.scans || 0}`);

function cls(t) {
  if (prefs.colour === 'pos') return 'w ' + (TINT[t.upos] || '');
  const lost = t.status === 'partial' || (t.status === 'unknown' && t.upos !== 'PROPN');
  return 'w' + (prefs.colour === 'built' ? ['compound', 'annotated', 'derived'].includes(t.status) ? ' made' : lost ? ' lost' : '' : '');
}
/* One stop for the Tab key; arrow keys then move from word to word. */
const reading = () => ({tabindex: '0', role: 'group', 'aria-label': 'Page text. Use the left and right arrow keys to look up each word.',
  onclick: e => { const w = e.target.closest('.w'); if (w) select(+w.dataset.i); },
  onkeydown: e => {
    const step = {ArrowRight: 1, ArrowLeft: -1}[e.key];
    if (!step) return;
    e.preventDefault();
    let i = open.selected ?? (step > 0 ? -1 : open.page.tokens.length);
    do i += step; while (open.page.tokens[i] && open.page.tokens[i].kind !== 'word');
    if (open.page.tokens[i]) select(i);
  }});

function textView() {
  const {page} = open;
  const box = h('article', {class: 'text', lang: 'af', ...reading()});
  let p = h('p');
  page.tokens.forEach((t, i) => {
    const s = page.text.slice(t.start, t.end);
    if (t.kind === 'space' && s.includes('\n\n')) { box.append(p); p = h('p'); }
    else p.append(t.kind === 'word' ? h('span', {class: cls(t), 'data-i': String(i)}, s) : s);
  });
  box.append(p);
  return box;
}
/* Rough printed width of some text, to find a word inside a box that includes its punctuation. */
const wide = s => [...s].reduce((n, c) => n + (/[.,;:!'’‘|ijlI]/.test(c) ? .5 : /["“”()\-frt]/.test(c) ? .7 : /[mwMW—]/.test(c) ? 1.5 : 1), 0);
function scanView() {
  const {page} = open;
  const box = h('div', {class: 'scan', ...reading()}, shownPage(''));
  let k = 0;
  page.tokens.forEach((t, i) => {
    if (t.kind !== 'word') return;
    while (k < page.words.length && page.words[k].end <= t.start) k++;
    const w = page.words[k];
    if (!w || w.start > t.start) return;
    // Where a line break cut the word, each half has its own box.
    const cut = w.boxes.length > 1 ? w.start + w.cut : w.end;
    w.boxes.forEach((b, j) => {
      const from = j ? cut : w.start, to = j ? w.end : cut, len = wide(page.text.slice(from, to));
      const at = wide(page.text.slice(from, Math.max(t.start, from)));
      const a = Math.max(t.start, from), z = Math.min(t.end, to);
      if (z <= a || !len) return;
      const el = h('span', {class: cls(t), 'data-i': String(i)});
      Object.assign(el.style, {left: (b[0] + b[2] * at / len) * 100 + '%', width: b[2] * wide(page.text.slice(a, z)) / len * 100 + '%',
        top: (b[1] - b[3] * .12) * 100 + '%', height: b[3] * 1.24 * 100 + '%'});
      box.append(el);
    });
  });
  return box;
}
function mark(i) {
  const t = open.page.tokens[i];
  for (const el of main.querySelectorAll('.w')) {
    const o = open.page.tokens[el.dataset.i];
    el.classList.toggle('on', +el.dataset.i === i);
    el.classList.toggle('pair', +el.dataset.i !== i && t.mwe != null && o.mwe === t.mwe);
  }
}
async function select(i) {
  const {page, doc, n} = open, t = page.tokens[i];
  open.selected = i;
  mark(i);
  await show(page.text.slice(t.start, t.end), {upos: t.upos, token: t, sentence: sentenceAt(page.text, t.start), document_id: doc.id, page: n - 1});
  $('.w.on', main)?.scrollIntoView({block: 'nearest'});
}
function sentenceAt(text, at) {
  const from = Math.max(text.lastIndexOf('\n\n', at) + 1, ...[...text.slice(0, at).matchAll(/[.!?]["”’)]*\s+(?=\S)/g)].slice(-1).map(m => m.index + m[0].length), 0);
  const rest = text.slice(at), end = rest.search(/[.!?]["”’)]*(\s|$)|\n\n/);
  const tail = end < 0 ? rest : rest.slice(0, end) + (rest.slice(end).match(/^[.!?]["”’)]*/)?.[0] ?? '');
  return (text.slice(from, at) + tail).trim().slice(0, 600);
}

/* ------------------------------------------------------------- word panel */
let asked = 0;
async function show(word, ctx = {}) {
  const mine = ++asked;
  const q = (w, u) => api('word?q=' + encodeURIComponent(w) + (u && u !== 'X' ? '&upos=' + u : ''));
  let a, whole;
  try { [a, whole] = await Promise.all([q(word, ctx.upos), ctx.token?.expression && q(ctx.token.expression, 'VERB')]); }
  catch (e) { return say(e.message); }
  if (mine !== asked) return;
  if (!ctx.token) unmark();
  fill(panel, 
    h('button', {class: 'plain close', onclick: hide}, 'Close'),
    h('h2', {class: 'word', lang: 'af'}, word),
    h('p', {class: 'small'}, [ctx.token && POS[ctx.upos], a.note].filter(Boolean).join('. ')),
    whole && h('section', {}, h('p', {class: 'acts'}, 'Here it is half of the verb ', h('strong', {lang: 'af'}, ctx.token.expression), ':'),
      gloss(whole).slice(0, 3).join('; '), ' ', saveButton(whole, ctx.token.expression, ctx)),
    split(a),
    a.suggestions.length > 0 && h('p', {class: 'sugg'}, 'Misread? Perhaps ', a.suggestions.map((s, i) => [i ? ', ' : '',
      h('button', {class: 'plain', lang: 'af', onclick: () => ctx.token ? fix(ctx.token, word, s) : show(s)}, s)])),
    a.kind === 'unknown' && h('p', {class: 'acts'}, 'None of the dictionaries has this word and it doesn’t split into known parts. It may be a name, a foreign word or a scanning mistake.'),
    h('div', {class: 'row acts'}, saveButton(a, word, ctx)),
    a.entries.slice(0, 8).map(entry),
    ctx.token && open.doc && h('details', {}, h('summary', {}, 'Correct this word'),
      h('form', {onsubmit: e => { e.preventDefault(); fix(ctx.token, word, $('input', e.target).value); }},
        h('input', {value: word, lang: 'af', 'aria-label': 'Corrected word', required: true, maxlength: '200'}), h('button', {}, 'Correct'))));
  panel.hidden = false;
  document.body.classList.add('has-panel');
  panel.scrollTop = 0;
}
function hide() {
  panel.hidden = true; asked++;
  document.body.classList.remove('has-panel');
  unmark();
}
function unmark() {
  if (open) open.selected = null;
  main.querySelectorAll('.on, .pair').forEach(e => e.classList.remove('on', 'pair'));
}
const gloss = a => [...new Set(a.entries.slice(0, 3).flatMap(e => e.senses.map(s => s.gloss)))];

function split(a) {
  if (!a.parts.length) return null;
  const how = a.source === 'aucopro' ? 'Split by linguists (AuCoPro)' : a.source === 'wiktionary' ? 'Split given by Wiktionary'
    : a.kind === 'derived' ? 'Worked out from its prefix or suffix'
    : a.confidence >= .9 ? 'Split by the reader' : 'Split by the reader, less certain';
  return h('section', {},
    h('ul', {class: 'split', lang: 'af'}, a.parts.map(p => {
      if (p.role === 'link') return h('li', {class: 'link'}, h('b', {}, p.text), h('small', {lang: 'en'}, p.text === '-' ? '' : 'joins'));
      if (p.kind === 'affix') return h('li', {class: 'affix'}, h('b', {}, p.text), h('small', {lang: 'en'}, p.gloss[0]));
      return h('li', {class: p.gloss.length ? '' : 'none'}, h('button', {onclick: () => show(p.text), 'aria-label': 'Look up ' + p.text},
        h('b', {}, p.text), h('small', {lang: 'en'}, p.gloss.map(short).filter((g, i, all) => all.indexOf(g) === i).slice(0, 2).join(', ') || (p.kind === 'unknown' ? 'not recognised' : 'no translation'))));
    })),
    h('p', {class: 'small'}, how + '.'));
}
const short = g => { const s = g.replace(/\s*\([^)]*\)/g, '').replace(/^(an?|the) /i, '').replace(/[.;,\s]+$/, '') || g; return s.length > 44 ? s.slice(0, 42).trimEnd() + '…' : s; };

function entry(e) {
  const forms = [...new Set(e.forms.map(f => f.form))].slice(0, 6);
  return h('section', {class: 'entry'},
    h('h3', {lang: 'af'}, e.headword), h('span', {class: 'small'}, [POS[e.upos], e.reading].filter(Boolean).join('  ')),
    h('ol', {}, e.senses.slice(0, 10).map(s => h('li', {}, s.register && h('i', {class: 'small'}, s.register + ' '), s.gloss,
      s.example && h('q', {lang: 'af'}, s.example)))),
    forms.length > 0 && h('p', {class: 'small'}, 'Forms: ', h('span', {lang: 'af'}, forms.join(', '))),
    h('p', {class: 'small'}, SOURCE[e.source] || e.source));
}
function saveButton(a, surface, ctx) {
  const parts = a.parts.map(p => p.text + (p.role !== 'link' && p.gloss.length ? ` (${short(p.gloss[0])})` : '')).join(' + ');
  const text = gloss(a).slice(0, 4).join('; ') || a.parts.filter(p => p.gloss.length && p.kind !== 'affix').map(p => short(p.gloss[0])).join(' + ');
  const b = h('button', {class: 'main', onclick: attempt(async () => {
    await api('vocab', {method: 'POST', json: {lemma: a.lemma, surface, gloss: text, breakdown: parts, sentence: ctx.sentence || '',
      document_id: ctx.document_id ?? null, page: ctx.page ?? null}});
    b.textContent = 'Saved'; b.disabled = true;
  })}, 'Save ' + a.lemma);
  return b;
}
const fix = attempt(async (t, was, text) => {
  open.page = await api(`documents/${open.doc.id}/pages/${open.n - 1}/fix`, {method: 'POST', json: {start: t.start, end: t.end, was, text}});
  open.selected = null;
  drawPage();
  const i = open.page.tokens.findIndex(x => x.start === t.start && x.kind === 'word');
  if (i >= 0) select(i); else hide();
});

/* ------------------------------------------------------------------ words */
async function exportAnki() {
  const url = URL.createObjectURL(new Blob([await api('vocab/anki')], {type: 'text/plain'}));
  h('a', {href: url, download: 'afrikaans-anki.txt'}).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
async function words() {
  const mine = ticket;
  const [list, sources] = await Promise.all([api('vocab'), api('sources')]);
  if (mine !== ticket) return;
  fill(main, h('div', {class: 'wrap'},
    h('div', {class: 'head'}, h('h1', {}, 'My words'), list.length > 0 && h('button', {onclick: attempt(exportAnki)}, 'Export for Anki')),
    !list.length ? h('p', {}, 'No words yet. While reading, choose a word and save it here.')
      : h('ul', {class: 'vocab'}, list.map(w => {
        const input = h('input', {value: w.gloss, 'aria-label': 'Meaning of ' + w.lemma, maxlength: '2000',
          onchange: attempt(async () => { await api('vocab/' + w.id, {method: 'PATCH', json: {gloss: input.value}}); say('Meaning updated'); })});
        return h('li', {}, h('b', {lang: 'af'}, w.lemma),
          h('div', {}, input, w.breakdown && h('p', {class: 'small'}, w.breakdown), w.sentence && h('q', {lang: 'af'}, w.sentence),
            w.document && h('a', {class: 'small', href: `#/read/${w.document_id}/${w.page + 1}`}, w.document)),
          h('button', {class: 'plain danger', 'aria-label': 'Remove ' + w.lemma, onclick: attempt(async () => { await api('vocab/' + w.id, {method: 'DELETE'}); words(); })}, 'Remove'));
      })),
    h('section', {class: 'credits small'}, h('h2', {}, 'Dictionaries and data'),
      h('ul', {}, sources.map(s => h('li', {}, h('a', {href: s.url, rel: 'noreferrer'}, s.title), ', ' + s.licence))),
      notices && h('p', {}, h('a', {href: notices}, 'All sources and licences')))));
}

/* ----------------------------------------------------------------- routes */
function route() {
  ticket++;
  open = null;
  hide();
  document.title = 'Afrikaans reader';
  const [, where = '', id, n] = location.hash.split('/');
  for (const a of document.querySelectorAll('[data-nav]')) {
    if ((a.dataset.nav === 'words') === (where === 'words')) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  main.scrollTop = 0;
  const page = where === 'read' ? () => read(id, +n || 1) : where === 'words' ? words : library;
  page().catch(e => fill(main, h('div', {class: 'notice'}, h('h2', {}, 'This page didn’t open'), h('p', {}, e.message), h('a', {class: 'button', href: '#/'}, 'Go to the library'))));
}
addEventListener('hashchange', route);
addEventListener('keydown', e => { if (e.key === 'Escape' && !panel.hidden) hide(); });
$('#find').addEventListener('submit', e => { e.preventDefault(); const q = $('#q').value.trim(); if (q) show(q); });
route();
