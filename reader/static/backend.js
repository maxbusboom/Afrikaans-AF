/* How the page reaches the reader when it runs as a server. On the website, reader/web/backend.js takes this file's place. */
export async function request(path, {method = 'GET', json, file} = {}) {
  const opt = {method};
  if (json) Object.assign(opt, {body: JSON.stringify(json), headers: {'Content-Type': 'application/json'}});
  if (file) { opt.body = new FormData(); opt.body.append('file', file); }
  let r;
  try { r = await fetch('/api/' + path, opt); }
  catch { throw new Error('The reader isn’t running. Start it again, then reload this page.'); }
  if (!r.ok) {
    const d = (await r.json().catch(() => ({}))).detail;
    throw new Error(typeof d === 'string' ? d : 'That didn’t work (error ' + r.status + ').');
  }
  return r.status === 204 ? null : r.headers.get('content-type').includes('json') ? r.json() : r.text();
}
export function picture(img, doc, n, version) { img.src = `/api/documents/${doc}/pages/${n}/image?v=${version}`; }
export const notices = null;
export const where = 'Your files and saved words are kept on the computer running this reader.';
