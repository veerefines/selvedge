// The panel shows Selvedge itself, so its jobs and versions are the same everywhere. This file hands over the page or form
// you press the button on, and puts your answers into that same form. The one button at the top says what this page needs.
const APP = "http://127.0.0.1:5050", $ = id => document.getElementById(id);
let waiting, asked = null;  // asked: the tab and documents the last form was read from, and its id
const reads = new Map();  // the last few of those, so what comes back for one can only go to that one
let ready = false, wanted = null, mode = "job", page = null;  // wanted: what to start once Selvedge is up. mode: what it's showing. page: what the tab is, from card.js
const DOES = {create: "Create account & autofill", signIn: "Sign in & autofill", form: "Autofill", posting: "Tailor my resume"};
function show() {
  const formy = page && page.kind !== "posting", read = asked && asked.tab === page?.tab && asked.key === page?.key, here = mode === "fill" && read, back = read && mode === "job" && page.kind !== "posting";
  document.body.classList.toggle("light", mode === "fill"); $("menu").hidden = mode !== "fill";
  $("use").hidden = here;  // the form's own next step is the button then
  $("use").textContent = mode === "prep" ? "Add this page to my prep" : back ? "Back to autofill" : DOES[page?.kind] || "Tailor my resume";
  $("use").onclick = () => back ? tell({view: "fill"}) : start({tab: page?.tab, kind: mode === "prep" ? "posting" : page?.kind || "posting", sure: true});
  $("other").textContent = formy ? "Tailor my resume" : "Fill in a form"; $("other").hidden = mode === "prep" || here && page.kind !== "form";  // some postings have the form on the same page
  $("other").onclick = () => start({tab: page?.tab, kind: formy ? "posting" : "form", sure: true});
}
async function look() {
  const tab = await current(); if (!tab) return;
  page = {tab: tab.id, ...await chrome.tabs.sendMessage(tab.id, {ask: true}, {frameId: 0}).catch(() => null)}; show();
}
async function start(what) {
  if (!what) return;
  if (!ready) { wanted = what; return; }
  if (what.kind === "posting") tailor(what.tab); else readForm(what.tab, {sure: what.sure});
}

function connect() {
  $("off").hidden = true; $("app").hidden = false;
  $("app").src = APP + "/";
  clearTimeout(waiting);
  waiting = setTimeout(() => { $("off").hidden = false; $("app").hidden = $("top").hidden = true; }, 6000);
}
addEventListener("message", e => {
  if (e.origin !== APP || e.source !== $("app").contentWindow ) return;
  if (["prep", "job", "fill"].includes(e.data)) { mode = e.data; return show(); }
  const at = reads.get(e.data?.read);
  if (e.data?.read && !at) return tell({ask: e.data.ask, ...e.data.go ? {went: {moved: false, errors: ["This form was read too long ago. Reload the page, then try again."]}} : {filled: []}});
  if (e.data?.fill) return fill(at, e.data.fill, e.data.account, e.data.ask);
  if (e.data?.show) { const [n, id] = e.data.show.split("-"); if (at.docs[n]) inFrame(at.tab, at.docs[n], id => selvedge.show(id), +id).catch(() => {}); return; }
  if (e.data?.go) return go(at, e.data.go, e.data.terms, e.data.ask);
  if (e.data?.grow) return readForm(at.tab, {grow: e.data.grow});
  if (e.data !== "ready") return;
  clearTimeout(waiting);
  $("top").hidden = $("app").hidden = false; $("off").hidden = true;
  ready = true; start(wanted); wanted = null;
});
$("again").onclick = connect; $("menu").onclick = () => tell({view: "new"});

// Runs in the page: what you selected, if it's long enough to be a posting, or else everything on it.
function read() {
  const chosen = String(getSelection()).trim();
  return {url: location.href, title: document.title, text: chosen.length > 300 ? chosen : document.body.innerText};
}
const current = async () => (await chrome.tabs.query({active: true, currentWindow: true}))[0];
const UNREAD = "This page can't be read. Browser pages, the Chrome Web Store and pages without https can't be. If it's a job page, reload it and try again.";
const tell = message => $("app").contentWindow.postMessage(message, APP);
// grow: the blocks to add first, on a page that asks for each job and school. after: the button that led here.
// sure: started from the panel's own button, not the card.
async function readForm(tab, {grow = null, after = "", sure = false} = {}) {
  $("note").textContent = "Reading the form…"; $("use").disabled = true;
  try {
    const target = {tabId: tab, allFrames: true};
    await chrome.scripting.executeScript({target, files: ["form.js"]});
    const docs = (await chrome.scripting.executeScript({target, func: async grow => { if (self !== top && !globalThis.selvedgeTrusts?.()) return null;  // an advert or a chat box, which shouldn't get your answers
      if (grow) await selvedge.grow(grow); return selvedge.scan(); }, args: [grow]})).filter(d => d.result), top = docs.find(d => d.frameId === 0) || docs[0];
    asked = {id: crypto.randomUUID(), tab, docs: docs.map(d => d.documentId), top: top.documentId, key: await inFrame(tab, top.documentId, () => globalThis.selvedgePage?.()?.key)};
    reads.set(asked.id, asked); if (reads.size > 5) reads.delete(reads.keys().next().value);
    tell({form: {id: asked.id, sure, known: await inFrame(tab, asked.top, () => !!globalThis.selvedgeKnows?.()), url: top.result.url, title: top.result.title, frames: top.result.frames, step: top.result.step, lists: top.result.lists, grown: !!grow, after, errors: top.result.errors, fields: docs.flatMap((d, n) => d.result.fields.map(f => ({...f, id: `${n}-${f.id}`})))}});
    $("note").textContent = "";
  } catch { $("note").textContent = UNREAD; }
  $("use").disabled = false; look();
}
const inFrame = async (tabId, doc, func, ...args) => (await chrome.scripting.executeScript({target: {tabId, documentIds: [doc]}, func, args}))[0].result, inTop = (at, func, ...args) => inFrame(at.tab, at.top, func, ...args);
// Presses the page's own button, because you pressed the same one here. Then reads whatever comes next.
const topDoc = async tabId => (await chrome.scripting.executeScript({target: {tabId}, func: () => 1}))[0].documentId;
async function go(at, kind, terms = "", ask) {
  let got = {moved: true, errors: []};
  // Chrome may keep a page that's been left frozen instead of closing it, and then it never answers. So this watches for a new one. A question asked in the middle of the change can go unanswered too, so it asks again.
  let over = false; const pause = () => new Promise(r => setTimeout(r, 500)), replaced = async () => { while (!over) { await pause(); const now = await Promise.race([topDoc(at.tab).catch(() => ""), pause().then(pause)]); if (now && now !== at.top) return got; } };
  try { got = await Promise.race([inTop(at, (k, t) => selvedge.go(k, t), kind, terms), replaced()]) || got; }  // nothing at all also means it was replaced
  catch {}  // the same, but Chrome did say
  if (got.moved) { await pause(); for (let n = 0; n < 40 && (await chrome.tabs.get(at.tab)).status !== "complete"; n++) await new Promise(r => setTimeout(r, 250)); }
  over = true;
  tell({went: got, ask});
  if (got.moved) readForm(at.tab, {after: kind});
}
// Only into the documents the questions came from. If one has been left or reloaded since, its answers aren't put anywhere.
async function fill(at, answers, account, ask) {
  const done = [];
  if (account) try { if (await inTop(at, a => selvedge.account(a), account)) done.push({id: "account", ok: true}); } catch {}
  for (const [n, doc] of at.docs.entries()) {
    const mine = answers.filter(a => a.id.startsWith(n + "-")).map(a => ({id: +a.id.split("-")[1], value: a.value, near: a.near, change: a.change}));
    if (mine.length) try {
      const [{result}] = await chrome.scripting.executeScript({target: {tabId: at.tab, documentIds: [doc]}, func: a => selvedge.fill(a), args: [mine]});
      done.push(...result.map(r => ({...r, id: `${n}-${r.id}`})));
    } catch {}
  }
  tell({filled: done, ask});
}
async function tailor(tabId) {
  $("note").textContent = "";
  try {
    const [{result}] = await chrome.scripting.executeScript({target: {tabId}, func: read});
    tell(result);
  } catch {
    $("note").textContent = UNREAD;
  }
}
chrome.runtime.onMessage.addListener(async (m, sender) => { if ("page" in m && sender.tab && sender.tab.id === (await current())?.id) { page = {tab: sender.tab.id, ...m.page}; show(); } });
chrome.tabs.onActivated.addListener(look); chrome.tabs.onUpdated.addListener((id, change) => { if (change.status === "complete") look(); });
chrome.windows.getCurrent().then(w => {
  // Chrome stops the background part now and then, which cuts this off, so it's joined again.
  const join = () => { const port = chrome.runtime.connect({name: String(w.id)}); port.onMessage.addListener(start); port.onDisconnect.addListener(() => setTimeout(join, 500)); };
  join(); chrome.runtime.sendMessage({pressed: true}).then(start);
});
show(); look(); connect();
