import {loadPyodide} from './vendor/pyodide.mjs';

/* Runs the reader's Python. The page starts two of these: "desk" for words, "scanner" for files. */
const query = self.location.search, at = p => new URL(p, self.location).href;

async function bytes(path) {
  const r = await fetch(at(path) + query);
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  const data = new Uint8Array(await r.arrayBuffer());
  if (data[0] !== 0x1f || data[1] !== 0x8b) return data;      // the server has unpacked it already
  return new Uint8Array(await new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
}
const again = async f => { try { return await f(); } catch { await new Promise(r => setTimeout(r, 1500)); return f(); } };

let py, reader, tess;
async function start() {
  const scans = self.name === 'scanner';
  const names = ['dictionary-cc.sqlite', 'dictionary-gpl.sqlite', 'dictionary-lgpl.sqlite', 'splitter.json', 'tagger.json'];
  const [, code, ...data] = await Promise.all([
    again(() => loadPyodide({indexURL: at('vendor/')})).then(async p => {
      py = p;
      if (scans) await again(() => py.loadPackage(['numpy', 'pillow', at('vendor/PDFIUM_WHEEL')], {messageCallback() {}}));
    }),
    again(() => bytes('python.zip')), ...names.map(n => again(() => bytes(`data/${n}.gz`)))]);
  py.unpackArchive(code, 'zip', {extractDir: '/app'});
  py.FS.mkdirTree('/app/data');
  names.forEach((n, i) => py.FS.writeFile('/app/data/' + n, data[i]));
  py.runPython('import sys; sys.path.insert(0, "/app")');
  reader = py.pyimport('reader.browser');
  reader.start(scans ? recognise : null);
}
let started;

async function loadTesseract() {
  const {default: TesseractCore} = await import(at('vendor/tesseract-core-simd-lstm.mjs'));
  const [mod, model] = await Promise.all([TesseractCore({locateFile: f => at('vendor/' + f)}), again(() => bytes('data/afr.traineddata.gz'))]);
  mod.FS.writeFile('afr.traineddata', model);
  const api = new mod.TessBaseAPI();
  if (api.Init(null, 'afr', 1)) throw new Error('The text recognition could not start.');
  mod.FS.unlink('afr.traineddata');
  api.SetVariable('thresholding_method', '2');
  api.SetVariable('user_defined_dpi', '300');
  tess = {mod, api};
}
/* Python calls this for each image. It can't wait for a download, so it says when Tesseract isn't here yet. */
function recognise(image, psm) {
  if (!tess) return undefined;      // None in Python; null would not be
  const {mod, api} = tess, data = image.toJs();
  image.destroy?.();
  tess = null;      // until this has worked, in case Tesseract crashes
  mod.FS.writeFile('/input', data);
  api.SetVariable('tessedit_pageseg_mode', String(psm));
  if (api.SetImageFile(1, 0)) throw new Error('unreadable image');
  api.Recognize(null);
  const tsv = api.GetTSVText(0);
  tess = {mod, api};
  return tsv;
}

let held = null;      // the document now unpacked in Python's file system
async function hold(id, blob) {
  if (held !== id) {
    held = null;
    py.FS.writeFile('/file', new Uint8Array(await blob.arrayBuffer()));
    held = id;
  }
}
const jobs = {
  ready: () => null,
  async open(blob, name) { held = null; await hold('new', blob); return JSON.parse(reader.open_file(name)); },
  async read(id, blob, kind, n, force, turn) {
    await hold(id, blob);
    let r = JSON.parse(reader.read(kind, n, force, turn));
    if (r.needs_ocr) { await again(loadTesseract); r = JSON.parse(reader.read(kind, n, force, turn)); }
    if (!r.error) r.image = new Blob([py.FS.readFile('/page.jpg')], {type: 'image/jpeg'});
    return r;
  },
};
let queue = Promise.resolve();
self.onmessage = ({data: {id, name, args}}) => {
  queue = queue.then(async () => {
    try { await (started ??= start()); }
    catch (e) {
      console.error(e);
      return postMessage({id, error: 'The reader could not be downloaded. Check your connection and try again.', fatal: true, offline: true});
    }
    try {
      const result = jobs[name] ? await jobs[name](...args) : JSON.parse(reader.call(name, JSON.stringify(args)));
      if (result?.problem) postMessage({id, error: result.problem}); else postMessage({id, result});
    } catch (e) {
      console.error(e);     // Python or Tesseract has crashed, or run out of memory
      postMessage({id, error: 'This could not be read. It may be too large for this browser.', fatal: true});
    }
  });
};
