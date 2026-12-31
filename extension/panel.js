// The panel sits in the page you're on (card.js puts it there) and shows Selvedge itself, so its jobs and versions are the same everywhere. This file tells it which page you're on,
// hands over that page or its form, and presses the page's buttons when you press the same one here.
const APP = "http://127.0.0.1:5050", $ = id => document.getElementById(id);
let waiting, ready = false, mode = "fill", page = null;  // mode: what Selvedge is showing. page: what the tab is, from card.js
const reads = new Map();  // the last few forms, by id: their tab and documents, so what comes back for one can only go to that one
const tell = message => $("app").contentWindow.postMessage(message, APP), note = text => { $("note").textContent = text; };
const show = () => { $("use").hidden = mode !== "prep"; };
$("use").onclick = async () => tailor(mine);
$("again").onclick = connect; $("settings").onclick = () => tell({view: "settings"});
let mine = 0;  // this tab
let agent = null;  // {ticket}, if this tab is one of the agent's
const tellTab = message => chrome.tabs.sendMessage(mine, message, {frameId: 0}).catch(() => {});
// Loading another page takes this panel with it. This is what the next one goes on from: that it was open, and which button was just pressed.
const remember = doing => chrome.storage.session.set({[mine]: {open: true, ...(doing && {doing: {...doing, at: Date.now()}})}});
$("close").onclick = async () => { await chrome.storage.session.remove("prep"); await chrome.storage.session.set({[mine]: {closed: true}}); tellTab({panel: false}); };
// A page could lay something over the panel to trick a press out of you, and take it away again before the press is acted on.
// So while something covers it, and half a second after, the panel takes no presses and nothing is sent to the page.
const COVERED = "Something on this page is covering Selvedge, so nothing was filled in or sent. Close it, then try again.";
let covered = true, clear;
new IntersectionObserver(all => {
  clearTimeout(clear);
  if (all.at(-1).isVisible) { clear = setTimeout(() => { covered = false; $("app").style.pointerEvents = ""; if ($("note").textContent === COVERED) note(""); }, 500); return; }
  covered = true; $("app").style.pointerEvents = "none"; clear = setTimeout(() => note(COVERED), 1000);  // not for a moment, such as the panel sliding in
}, {trackVisibility: true, delay: 100}).observe($("app"));

const uncovered = async () => { for (let n = 0; covered && n < 50; n++) await new Promise(r => setTimeout(r, 100)); };  // a panel that just opened isn't clear yet
const inFrame = async (tabId, doc, func, ...args) => (await chrome.scripting.executeScript({target: {tabId, documentIds: [doc]}, func, args}))[0].result, inTop = async (tabId, func, ...args) => (await chrome.scripting.executeScript({target: {tabId}, func, args}))[0].result;
// Tells Selvedge what's beside it. Only a job page is read, so nothing about any other page goes anywhere.
async function look(found) {
  const at = {tab: mine, ...(found === undefined ? await tellTab({ask: true}) : found)};
  if (page && page.tab === at.tab && page.key === at.key) return;
  page = at; if (!ready) return;
  note("");
  const more = at.kind || agent ? await inTop(at.tab, read).catch(() => null) : null;
  if (page === at) { tell({page: {...at, ...more}}); byItself(); }
}
// An application is filled in as soon as it's there. Not while something else is under way, and each step only once.
let busy = 1, last = "";  // busy until goOn has seen whether a button on the page before this one led here
const during = task => async (...a) => { busy++; try { return await task(...a); } finally { busy = Math.max(0, busy - 1); byItself(); } };
async function byItself() {
  if (agent && !busy && page && page.key !== last && !page.auto) {  // what comes next is up to Selvedge, which knows how the job stands. A page that isn't about a job yet may only be loading
    const was = page; if (!was.kind) await rest(6000);
    while (covered || document.hidden) await rest(500);
    if (busy || page !== was || page.key === last || page.auto) return;
    last = was.key; return was.kind === "form" ? readForm(mine, {auto: true}) : tell({begin: was.kind || "none"});
  }
  if (busy || !page?.auto || page.key === last) return;
  last = page.key; tell({opening: "Reading the application"});
  await uncovered(); while (agent && (covered || document.hidden)) await rest(500);  // its window can be behind another one for a while
  if (covered || busy || page?.key !== last) return tell({opening: ""});
  readForm(mine, {auto: true});
}

const off = () => { clearTimeout(waiting); $("off").hidden = false; $("app").hidden = $("top").hidden = true; };
async function connect() {
  $("off").hidden = true; $("app").hidden = false; ready = false; page = null; busy = 1; last = "";
  clearTimeout(waiting); waiting = setTimeout(off, 6000);
  try {
    const {key} = await (await fetch(APP + "/api/panel", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"})).json(), {prep} = await chrome.storage.session.get("prep");
    $("app").src = `${APP}/?panel=${key}${prep && !await tellTab({ask: true}) ? prep : "#fill"}`;  // on a page that isn't about a job, the prep you're collecting for
  } catch { off(); }
}
// The agent's tab can go behind another at any moment. Then what it opens or fills in by itself (alone) waits up to a minute for it.
// Your presses don't, and neither does the page's Next or Submit: by then you may have paused it.
const inView = async alone => { for (let n = 0; alone && agent && covered && n < 120; n++) await rest(500); return !covered; };
addEventListener("message", async e => {
  if (e.origin !== APP || e.source !== $("app").contentWindow) return;
  const m = e.data;
  if (m?.mode) { mode = m.mode; if (mode === "prep") chrome.storage.session.set({prep: m.at}); else chrome.storage.session.remove("prep"); return show(); }
  if (m === "again") return connect();  // Selvedge restarted, so it needs its new key
  if (m === "ready") { clearTimeout(waiting); $("top").hidden = $("app").hidden = false; $("off").hidden = true; ready = true; page = null; tell({agent}); return look().then(uncovered).then(goOn).finally(() => { busy = 0; byItself(); }); }
  if (m?.over && agent) { agent.sent = true; return chrome.storage.session.set({["agent" + mine]: agent}); }  // sent, so its tab can go when the next one opens
  if (m?.relook) { page = null; return look(); }
  if (m?.adrift && agent) { agent.adrift = true; return chrome.storage.session.set({["agent" + mine]: agent}); }  // no form here yet, so if you open it in another tab, the job goes along
  if (m?.setting) return chrome.tabs.get(mine).catch(() => null).then(tab => setting(m.setting, tab)).then(got => tell({filled: got, ask: m.ask}));
  if (m?.start && !await inView(m.alone)) { note(COVERED); return tell({opening: ""}); }
  if (m?.start) return m.start === "posting" ? tailor(m.tab) : m.start === "apply" ? apply(m.tab, m.keep) : readForm(m.tab, {sure: true});
  const at = reads.get(m?.read);
  if (!m?.read) return;
  if (!at) return tell({ask: m.ask, ...m.go ? {went: {moved: false, errors: ["This form was read too long ago. Reload the page, then try again."]}} : {filled: []}});
  if ((m.fill || m.go) && !await inView(m.alone && !m.go)) return tell({ask: m.ask, sorry: COVERED});
  if (m.fill) return fill(at, m.fill, m.account, m.ask);
  if (m.state) return state(at, m.ask);
  if (m.show) { const [n, id] = m.show.split("-"); if (at.docs[n]) inFrame(at.tab, at.docs[n], id => selvedge.show(id), +id).catch(() => {}); return; }
  if (m.go) return go(at, m.go, m);
  if (m.grow) return readForm(at.tab, {grow: m.grow});
  if (m.reread) return readForm(at.tab);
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
  given.heads = [...document.querySelectorAll("h1")].slice(0, 5).map(e => e.innerText.slice(0, 200)).join(" | ");
  return {url: location.href, title: document.title, given, known: !!globalThis.selvedgeKnows?.(), text: (chosen.length > 300 ? chosen : document.body.innerText).slice(0, 200000)};
}
const UNREAD = "This page can't be read. Browser pages, the Chrome Web Store and pages without https can't be. If it's a job page, reload it and try again.";
// grow: the blocks to add first, on a page that asks for each job and school. after: the button that led here.
// sure: you pressed the button for this very page.
const readForm = during(async (tab, {grow = null, after = "", sure = false, auto = false} = {}) => {
  last = page?.key; note("Reading the form…");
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
    last = key; tell({form: {id: at.id, tab, key, sure, auto, known, url: top.result.url, title: top.result.title, frames: top.result.frames, step: form.result.step, lists: top.result.lists, grown: !!grow, after, errors: form.result.errors, fields: docs.flatMap((d, n) => d.result.fields.map(f => ({...f, id: `${n}-${f.id}`})))}});
    note("");
  } catch { note(UNREAD); tell({opening: ""}); }
  look();
});
// Presses the page's own button, because you pressed the same one here. Then reads whatever comes next.
const rest = ms => new Promise(r => setTimeout(r, ms));
const settled = async tab => { for (let n = 0; n < 40 && (await chrome.tabs.get(tab)).status !== "complete"; n++) await rest(250); };
const thanked = async tabId => { try { const target = {tabId, allFrames: true}; await chrome.scripting.executeScript({target, files: ["form.js"]});
  return (await chrome.scripting.executeScript({target, func: () => (self === top || !!globalThis.selvedgeTrusts?.()) && selvedge.thanks()})).some(r => r.result); } catch { return false; } };
// Only the page's own thanks counts. It may ask for a code or a check first.
const wentThrough = async before => { for (let n = 0; n < 16 && !before; n++) { if (await thanked(mine)) return true; await rest(500); } return false; };
const go = during(async (at, kind, {terms = "", keep, ask, alone = false}) => {
  let got = {moved: true, errors: []};
  const before = kind === "send" && await thanked(at.tab);
  await remember({kind, before, keep});
  try { got = await inFrame(at.tab, at.form, (k, t, a) => selvedge.go(k, t, a), kind, terms, alone) || got; } catch {}  // no answer means that part of the page was replaced
  if (got.moved) { await rest(150); await settled(at.tab); }
  const sent = kind === "send" && !(got.errors.length && !got.moved) && await wentThrough(before);
  await remember();
  tell({went: {...got, sent}, ask});
  if (got.moved && kind !== "send") await readForm(at.tab, {after: kind});
});
// The same, when the page it led to is a new one: this panel is new too, and picks up where the last one was.
async function goOn() {
  const {doing} = (await chrome.storage.session.get(String(mine)))[mine] || {};
  if (!doing || Date.now() - doing.at > 90000) return remember();
  if (doing.kind === "apply") { tell({keep: doing.keep}); return apply(mine, doing.keep, doing.hop, doing.was); }
  if (doing.kind === "send") note("Checking that it went through…");
  await settled(mine);
  const went = doing.kind === "send" && {moved: true, errors: [], sent: await wentThrough(doing.before)};
  await look(); await remember(); note("");
  tell({keep: doing.keep, went});
  if (!went) await readForm(mine, {after: doing.kind});
}
// From a posting to its form. Some sites ask how you'd like to apply first, so this can take more than one press.
const apply = during(async (tab, keep, hop = 0, was = "") => {
  const alone = !!agent || !!keep?.unasked;  // no button was pressed on this page: the agent opened it, or Apply in Selvedge did
  // How to apply is asked on some sites, and that needs the next press, not more waiting.
  const asked = pressed => pressed && pressed !== "applyManually" && inTop(tab, () => !!document.querySelector('[data-automation-id="applyManually"]')?.offsetWidth).catch(() => false);
  const stop = why => { note(why); tell({opening: "", why}); };
  tell({opening: "Opening the application"});
  const opened = async (tries, pressed) => { for (; tries > 0; tries--) { await rest(200); if (await asked(pressed)) return false; if (["form", "create", "signIn"].includes((await tellTab({ask: true}))?.kind)) { await remember(); await readForm(tab); return true; } } };
  try {
    if ((hop || alone) && (await settled(tab), await opened(hop ? 30 : 10))) return;  // the last press led to this page, or the job's link leads straight to its form
    for (; hop < 3; hop++) {
      await chrome.scripting.executeScript({target: {tabId: tab}, files: ["form.js"]});
      const at = await inTop(tab, () => location.href); await remember({kind: "apply", keep, hop: hop + 1, was: at});
      let got = await inTop(tab, (again, alone) => selvedge.apply(again, alone), at === was, alone);
      for (let n = 0; alone && !got && n < 10; n++) { await rest(1000); got = await inTop(tab, (again, alone) => selvedge.apply(again, alone), at === was, true); }  // nobody's watching, so it waits for a button that's slow to appear
      was = at;
      if (!got) break;
      if (got.many) { await remember(); return stop("There's more than one job with an Apply button on this page. Open the right one there."); }
      if (got.url) return void await chrome.tabs.update(tab, {url: got.url});  // goOn takes it from there
      if (await opened(hop ? 40 : 20, got.pressed)) return;
    }
    await remember();
    // No Apply button, but questions with a Next or Submit: this is the form already, just not one that looks like it. A lone box with a Submit is more likely a newsletter.
    const asks = await inTop(tab, async () => { const {fields, step} = await selvedge.scan(); return step?.kind === "next" && fields.length > 0 || step?.kind === "send" && fields.length > 1; }).catch(() => false);
    if (asks) return void await readForm(tab, {sure: !alone && !hop});  // your press was for the page it was made on, not one it led to
    stop("Selvedge couldn't find an Apply button here. Press it on the page, and Selvedge goes on from there.");
  } catch { stop(UNREAD); }
});
const state = async (at, ask) => tell({ask, filled: (await Promise.all(at.docs.map((doc, n) => inFrame(at.tab, doc, () => [selvedge.state(), selvedge.more()]).then(([all, more]) => [...all.map((on, id) => ({id: `${n}-${id}`, on})), ...more ? [{more}] : []], () => [])))).flat()});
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
chrome.runtime.onMessage.addListener((m, sender) => { if ("beside" in m && sender.tab?.id === mine) look(m.beside); });
$("renew").onclick = () => chrome.tabs.create({url: "chrome://extensions/?id=" + chrome.runtime.id});
// After an update to Selvedge, the files on disk are newer than what Chrome has loaded, and the two don't work together. So then this only says what to do.
const updated = fetch("manifest.json").then(r => r.json()).then(m => m.version !== chrome.runtime.getManifest().version, () => false);
show(); chrome.tabs.getCurrent().then(async tab => {
  mine = tab?.id; if (mine) tellTab({here: true});
  agent = (await chrome.storage.session.get("agent" + mine))["agent" + mine] || null;
  if (await updated) $("update").hidden = !($("app").hidden = true); else connect();
});
// Apply can open the form in a tab of its own, and then the agent goes on there.
chrome.storage.session.onChanged.addListener(c => { if (agent && c["agent" + mine] && !c["agent" + mine].newValue) { agent = null; tell({agent}); } });
// Chrome can leave a frame inside a frame blank after a visit to another tab, until it's hidden and shown again.
document.addEventListener("visibilitychange", () => { if (document.hidden) return; $("app").style.visibility = "hidden"; requestAnimationFrame(() => requestAnimationFrame(() => { $("app").style.visibility = ""; })); });
