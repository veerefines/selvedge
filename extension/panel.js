// The panel shows Selvedge itself, so its jobs and versions are the same everywhere. This file tells it which page you're on,
// hands over that page or its form, and presses the page's buttons when you press the same one here.
const APP = "http://127.0.0.1:5050", $ = id => document.getElementById(id);
let waiting, ready = false, mode = "fill", page = null;  // mode: what Selvedge is showing. page: what the tab is, from card.js
const reads = new Map();  // the last few forms, by id: their tab and documents, so what comes back for one can only go to that one
const tell = message => $("app").contentWindow.postMessage(message, APP), note = text => { $("note").textContent = text; };
const show = () => { $("use").hidden = mode !== "prep"; };
$("use").onclick = async () => tailor((await current())?.id);
$("again").onclick = connect; $("settings").onclick = () => tell({view: "settings"});
const tellTab = panel => page?.tab && chrome.tabs.sendMessage(page.tab, {panel}, {frameId: 0}).catch(() => {});  // so its logo makes way, and comes back
$("close").onclick = async () => { await tellTab(false); close(); };
addEventListener("pagehide", () => tellTab(false));

const current = async () => (await chrome.tabs.query({active: true, currentWindow: true}))[0];
const inFrame = async (tabId, doc, func, ...args) => (await chrome.scripting.executeScript({target: {tabId, documentIds: [doc]}, func, args}))[0].result, inTop = async (tabId, func, ...args) => (await chrome.scripting.executeScript({target: {tabId}, func, args}))[0].result;
// Tells Selvedge what's beside it. Only a job page is read, so nothing about any other page goes anywhere.
async function look(found) {
  const tab = await current(); if (!tab) return;
  const at = {tab: tab.id, ...(found === undefined ? await chrome.tabs.sendMessage(tab.id, {ask: true}, {frameId: 0}).catch(() => null) : found)};
  if (page && page.tab === at.tab && page.key === at.key) return;
  page = at; tellTab(true); if (!ready) return;
  note("");
  const more = at.kind ? await inTop(at.tab, read).catch(() => null) : null;
  if (page === at) tell({page: {...at, ...more}});
}

function connect() {
  $("off").hidden = true; $("app").hidden = false; ready = false; page = null;
  $("app").src = APP + "/#fill";
  clearTimeout(waiting);
  waiting = setTimeout(() => { $("off").hidden = false; $("app").hidden = $("top").hidden = true; }, 6000);
}
addEventListener("message", e => {
  if (e.origin !== APP || e.source !== $("app").contentWindow) return;
  const m = e.data;
  if (["prep", "job", "fill"].includes(m)) { mode = m; return show(); }
  if (m === "ready") { clearTimeout(waiting); $("top").hidden = $("app").hidden = false; $("off").hidden = true; ready = true; page = null; return look(); }
  if (m?.setting) return setting(m.setting).then(got => tell({filled: got, ask: m.ask}));
  if (m?.start) return m.start === "posting" ? tailor(m.tab) : m.start === "apply" ? apply(m.tab) : readForm(m.tab, {sure: true});
  const at = reads.get(m?.read);
  if (!m?.read) return;
  if (!at) return tell({ask: m.ask, ...m.go ? {went: {moved: false, errors: ["This form was read too long ago. Reload the page, then try again."]}} : {filled: []}});
  if (m.fill) return fill(at, m.fill, m.account, m.ask);
  if (m.state) return state(at, m.ask);
  if (m.show) { const [n, id] = m.show.split("-"); if (at.docs[n]) inFrame(at.tab, at.docs[n], id => selvedge.show(id), +id).catch(() => {}); return; }
  if (m.go) return go(at, m.go, m.terms, m.ask);
  if (m.grow) return readForm(at.tab, {grow: m.grow});
});

// Runs in the page: what you selected, if it's long enough to be a posting, or else everything on it, and what the page tells search engines about the job.
function read() {
  const chosen = String(getSelection()).trim(), given = {};
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) try {
    const all = [JSON.parse(s.textContent)].flat().flatMap(x => x?.["@graph"] || x), job = all.find(x => [x?.["@type"]].flat().includes("JobPosting"));
    if (job) { given.role = String(job.title || ""); given.type = [job.employmentType || []].flat().join(", "); given.company = String(job.hiringOrganization?.name || (typeof job.hiringOrganization === "string" ? job.hiringOrganization : "")); const logo = [job.hiringOrganization?.logo].flat()[0]; given.logo = String(logo?.url || logo?.contentUrl || logo || ""); }
  } catch {}
  // The same, for sites that write it into the page's own tags, or only name themselves.
  const told = name => { const e = document.querySelector(`[itemtype*="schema.org/JobPosting"] [itemprop="${name}"]`); return (e?.content || e?.querySelector?.('[itemprop="name"]')?.content || e?.innerText || "").trim().slice(0, 120); };
  given.role ||= told("title"); given.type ||= told("employmentType"); given.company ||= told("hiringOrganization") || !globalThis.selvedgeBoard?.() && document.querySelector('meta[property="og:site_name"]')?.content.trim().slice(0, 120) || "";
  // The company's logo: one shown near the top of the page, else what the posting or the employer's own site gives. ground: the colour it's on, since some are white.
  const https = u => { try { const x = new URL(u, location.href); return u && x.protocol === "https:" && x.href.length < 2000 ? x.href : ""; } catch { return ""; } };
  const board = globalThis.selvedgeBoard?.();  // its own logo isn't the employer's
  const img = !board && [...document.images].find(i => { const r = i.getBoundingClientRect(); return i.naturalWidth > 15 && r.width > 15 && r.height > 10 && r.top + scrollY < 500 && r.width < 500 && https(i.currentSrc || i.src) && /logo|brand/i.test([i.alt, i.className, i.id, i.src, i.parentElement.className].join()); });
  if (img) { given.logo = https(img.currentSrc || img.src); for (let e = img; e && !given.ground; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor; if (!/, 0\)$|transparent/.test(c)) given.ground = c; } }
  else given.logo = https(given.logo) || (board || globalThis.selvedgeKnows?.() ? "" : https(document.querySelector('link[rel~="apple-touch-icon"], link[rel~="icon"]')?.getAttribute("href")));
  return {url: location.href, title: document.title, given, known: !!globalThis.selvedgeKnows?.(), text: (chosen.length > 300 ? chosen : document.body.innerText).slice(0, 200000)};
}
const UNREAD = "This page can't be read. Browser pages, the Chrome Web Store and pages without https can't be. If it's a job page, reload it and try again.";
// grow: the blocks to add first, on a page that asks for each job and school. after: the button that led here.
// sure: you pressed the button for this very page.
async function readForm(tab, {grow = null, after = "", sure = false} = {}) {
  note("Reading the form…");
  try {
    const target = {tabId: tab, allFrames: true};
    await chrome.scripting.executeScript({target, files: ["form.js"]});
    const docs = (await chrome.scripting.executeScript({target, func: async grow => { if (self !== top && !globalThis.selvedgeTrusts?.()) return null;  // an advert or a chat box, which shouldn't get your answers
      if (grow) await selvedge.grow(grow); return selvedge.scan(); }, args: [grow]})).filter(d => d.result), top = docs.find(d => d.frameId === 0) || docs[0];
    // The form can sit in a frame inside the employer's page, and its buttons are in there with it.
    const form = docs.filter(d => d.result.step).sort((a, b) => b.result.fields.length - a.result.fields.length)[0] || top;
    const at = {id: crypto.randomUUID(), tab, docs: docs.map(d => d.documentId), top: top.documentId, form: form.documentId};
    reads.set(at.id, at); if (reads.size > 12) reads.delete(reads.keys().next().value);
    const [key, known] = await inFrame(tab, at.top, () => [globalThis.selvedgePage?.()?.key, !!globalThis.selvedgeKnows?.()]);
    tell({form: {id: at.id, tab, key, sure, known, url: top.result.url, title: top.result.title, frames: top.result.frames, step: form.result.step, lists: top.result.lists, grown: !!grow, after, errors: form.result.errors, fields: docs.flatMap((d, n) => d.result.fields.map(f => ({...f, id: `${n}-${f.id}`})))}});
    note("");
  } catch { note(UNREAD); }
  look();
}
// Presses the page's own button, because you pressed the same one here. Then reads whatever comes next.
const topDoc = async tabId => (await chrome.scripting.executeScript({target: {tabId}, func: () => 1}))[0].documentId, rest = ms => new Promise(r => setTimeout(r, ms));
const settled = async tab => { for (let n = 0; n < 40 && (await chrome.tabs.get(tab)).status !== "complete"; n++) await rest(250); };
const thanked = async tabId => { try { const target = {tabId, allFrames: true}; await chrome.scripting.executeScript({target, files: ["form.js"]});
  return (await chrome.scripting.executeScript({target, func: () => (self === top || !!globalThis.selvedgeTrusts?.()) && selvedge.thanks()})).some(r => r.result); } catch { return false; } };
async function go(at, kind, terms = "", ask) {
  let got = {moved: true, errors: []};
  const before = kind === "send" && await thanked(at.tab);
  // Chrome may keep a page that's been left frozen instead of closing it, and then it never answers. So this watches for a new one. A question asked in the middle of the change can go unanswered too, so it asks again.
  let over = false; const pause = () => rest(500), replaced = async () => { while (!over) { await pause(); const now = await Promise.race([topDoc(at.tab).catch(() => ""), pause().then(pause)]); if (now && now !== at.top) return got; } };
  try { got = await Promise.race([inFrame(at.tab, at.form, (k, t) => selvedge.go(k, t), kind, terms), replaced()]) || got; }  // nothing at all also means it was replaced
  catch {}  // the same, but Chrome did say
  if (got.moved) { await pause(); await settled(at.tab); }
  over = true;
  if (kind === "send") {  // only the page's own thanks counts. It may ask for a code or a check first
    let sent = false; for (let n = 0; n < 16 && !sent && !before && !(got.errors.length && !got.moved); n++) { sent = await thanked(at.tab); if (!sent) await pause(); }
    return tell({went: {...got, sent}, ask});
  }
  tell({went: got, ask});
  if (got.moved) readForm(at.tab, {after: kind});
}
// From a posting to its form. Some sites ask how you'd like to apply first, so this can take more than one press.
async function apply(tab) {
  note("Opening the application…");
  const kind = async () => (await chrome.tabs.sendMessage(tab, {ask: true}, {frameId: 0}).catch(() => null))?.kind;
  try {
    for (let hop = 0, was = ""; hop < 3; hop++) {
      await chrome.scripting.executeScript({target: {tabId: tab}, files: ["form.js"]});
      const at = await inTop(tab, () => location.href), got = await inTop(tab, again => selvedge.apply(again), at === was); was = at;
      if (!got) break;
      if (got.url) { await chrome.tabs.update(tab, {url: got.url}); await rest(700); await settled(tab); }
      for (let n = 0; n < (hop ? 16 : 8); n++) { await rest(500); if (["form", "create", "signIn"].includes(await kind())) { await rest(700); return readForm(tab); } }
    }
    note("Press Apply on the page itself. Selvedge picks it up from there.");
  } catch { note(UNREAD); }
}
const state = async (at, ask) => tell({ask, filled: (await Promise.all(at.docs.map((doc, n) => inFrame(at.tab, doc, () => selvedge.state()).then(all => all.map((on, id) => ({id: `${n}-${id}`, on})), () => [])))).flat()});
// Only into the documents the questions came from. If one has been left or reloaded since, its answers aren't put anywhere.
async function fill(at, answers, account, ask) {
  const done = [];
  if (account) try { if (await inFrame(at.tab, at.top, a => selvedge.account(a), account)) done.push({id: "account", ok: true}); } catch {}
  for (const [n, doc] of at.docs.entries()) {
    const mine = answers.filter(a => a.id.startsWith(n + "-")).map(a => ({id: +a.id.split("-")[1], value: a.value, near: a.near, change: a.change}));
    if (mine.length) try { done.push(...(await inFrame(at.tab, doc, a => selvedge.fill(a), mine)).map(r => ({...r, id: `${n}-${r.id}`}))); } catch {}
  }
  tell({filled: done, ask});
}
async function tailor(tab) {
  note("");
  try { tell(await inTop(tab, read)); } catch { note(UNREAD); }
}
let mine = null;  // this window
chrome.runtime.onMessage.addListener((m, sender, reply) => { if (!("beside" in m) || sender.tab?.windowId !== mine) return; reply({panel: true}); current().then(tab => { if (tab?.id === sender.tab.id) look(m.beside); }); });
chrome.tabs.onActivated.addListener(() => look()); chrome.tabs.onUpdated.addListener((id, change) => { if (change.status === "complete") look(); });
chrome.windows.getCurrent().then(w => { mine = w.id; });
chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true});
// The files on disk can be newer than what Chrome has loaded, after an update to Selvedge.
fetch("manifest.json").then(r => r.json()).then(m => { $("update").hidden = m.version === chrome.runtime.getManifest().version; }, () => {});
$("renew").onclick = () => chrome.tabs.create({url: "chrome://extensions/?id=" + chrome.runtime.id});
show(); connect();
