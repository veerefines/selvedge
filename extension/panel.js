// The panel shows Selvedge itself, so its jobs and versions are the same everywhere. This file hands over the page
// or form you ask it to read, and puts the answers you approve into that same form.
const APP = "http://127.0.0.1:5050", $ = id => document.getElementById(id);
let waiting, asked = null;  // asked: the tab and documents the last form was read from

function connect() {
  $("off").hidden = true; $("app").hidden = false;
  $("app").src = APP + "/";
  clearTimeout(waiting);
  waiting = setTimeout(() => { $("off").hidden = false; $("app").hidden = $("top").hidden = true; }, 6000);
}
addEventListener("message", e => {
  if (e.origin !== APP || e.source !== $("app").contentWindow ) return;
  if (e.data === "prep" || e.data === "job") { $("use").textContent = e.data === "prep" ? "Add this page to my prep" : "Tailor for this page"; return; }
  if (e.data?.fill) return fill(e.data.fill, e.data.account);
  if (e.data?.go) return go(e.data.go);
  if (e.data?.grow) return readForm(asked.tab, e.data.grow);
  if (e.data !== "ready") return;
  clearTimeout(waiting);
  $("top").hidden = $("app").hidden = false; $("off").hidden = true;
});
$("again").onclick = connect;

// Runs in the page: what you selected, if it's long enough to be a posting, or else everything on it.
function read() {
  const chosen = String(getSelection()).trim();
  return {url: location.href, title: document.title, text: chosen.length > 300 ? chosen : document.body.innerText};
}
const current = async () => (await chrome.tabs.query({active: true, currentWindow: true}))[0];
const UNREAD = "Click the Selvedge icon in the toolbar first, so it may read this page. Browser pages and the Chrome Web Store can't be read.";
const tell = message => $("app").contentWindow.postMessage(message, APP);
$("fill").onclick = async () => {
  readForm((await current()).id);
};
// grow: the blocks to add first, on a page that asks for each job and school
async function readForm(tab, grow = null) {
  $("note").textContent = "Reading the form…"; $("fill").disabled = true;
  try {
    const target = {tabId: tab, allFrames: true};
    await chrome.scripting.executeScript({target, files: ["form.js"]});
    const docs = (await chrome.scripting.executeScript({target, func: async grow => { if (grow) await selvedge.grow(grow); return selvedge.scan(); }, args: [grow]})).filter(d => d.result), top = docs.find(d => d.frameId === 0) || docs[0];
    asked = {tab, docs: docs.map(d => d.documentId), top: top.documentId};
    tell({form: {url: top.result.url, title: top.result.title, frames: top.result.frames, step: top.result.step, lists: top.result.lists, grown: !!grow, fields: docs.flatMap((d, n) => d.result.fields.map(f => ({...f, id: `${n}-${f.id}`})))}});
    $("note").textContent = "";
  } catch { $("note").textContent = UNREAD; }
  $("fill").disabled = false;
}
const inTop = async (func, ...args) => (await chrome.scripting.executeScript({target: {tabId: asked.tab, documentIds: [asked.top]}, func, args}))[0].result;
// Presses the page's own button, because you pressed the same one here. Then reads whatever comes next.
async function go(kind) {
  let got = {moved: true, errors: []};
  try { got = await inTop(k => selvedge.go(k), kind); } catch {}  // the page was replaced while it waited, so it did move
  tell({went: got});
  if (got.moved) readForm(asked.tab);
}
// Only into the documents the questions came from. If one has been left or reloaded since, its answers aren't put anywhere.
async function fill(answers, account) {
  const done = [];
  if (account) try { if (await inTop(a => selvedge.account(a), account)) done.push({id: "account", ok: true}); } catch {}
  for (const [n, doc] of (asked?.docs || []).entries()) {
    const mine = answers.filter(a => a.id.startsWith(n + "-")).map(a => ({id: +a.id.split("-")[1], value: a.value, near: a.near, change: a.change}));
    if (mine.length) try {
      const [{result}] = await chrome.scripting.executeScript({target: {tabId: asked.tab, documentIds: [doc]}, func: a => selvedge.fill(a), args: [mine]});
      done.push(...result.map(r => ({...r, id: `${n}-${r.id}`})));
    } catch {}
  }
  tell({filled: done});
}
$("use").onclick = async () => {
  $("note").textContent = "";
  const tab = await current();
  try {
    const [{result}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: read});
    tell(result);
  } catch {
    $("note").textContent = UNREAD;
  }
};
connect();
