// Where the logo shows, and whether an application is filled in as soon as it opens (auto, unless it's false). off: hidden everywhere. hidden: the sites it's hidden on. Used by the background part and the panel.
// agent: a job for the agent to open, {url, ticket}. apply: one you pressed Apply for in Selvedge, {url, keep}. front: the ticket of one whose tab should come to the front.
const setting = async (m, from) => {
  if (m.agent) return opened(m.agent, from);
  if (m.apply) {  // not ok means it opens as a plain link
    const {auto, off, hidden = []} = await chrome.storage.local.get(["auto", "off", "hidden"]), {url, keep} = m.apply;
    return auto === false || off || !keep?.began || !URL.canParse(url) || hidden.includes(new URL(url).hostname) ? {ok: false} : opened({url, keep}, from);
  }
  if (m.front) return front(m.front);
  if ("logo" in m) await chrome.storage.local.set({off: !m.logo});
  if ("auto" in m) await chrome.storage.local.set({auto: !!m.auto});
  if (m.show) { const {hidden = []} = await chrome.storage.local.get("hidden"); await chrome.storage.local.set({hidden: hidden.filter(site => site !== m.show)}); }
  const {off, hidden = [], auto} = await chrome.storage.local.get(["off", "hidden", "auto"]);
  return {logo: !off, hidden, auto: auto !== false, agent: true};
};
// Apply in Selvedge, and the agent, open a new tab for each job, so nothing half filled in is ever left for the next one. It goes beside the tab that asked (from), in the same window.
async function opened({url, ticket, keep}, from) {
  if (!/^https:\/\/[^/]/.test(url)) return {ok: false};
  const all = await chrome.storage.session.get(null);
  const tab = await chrome.tabs.create({url: "about:blank", ...(from && {windowId: from.windowId, index: from.index + 1})});
  await chrome.storage.session.set(ticket ? {["agent" + tab.id]: {ticket}, [tab.id]: {open: true}} : {[tab.id]: {open: true, doing: {kind: "apply", keep, at: Date.now()}}});  // before the page loads, since it asks for this
  await chrome.tabs.update(tab.id, {url});
  if (ticket) for (const [k, v] of Object.entries(all)) if (v?.sent && /^agent\d+$/.test(k)) chrome.tabs.remove(+k.slice(5)).catch(() => {});  // what's sent needs no tab
  return {ok: true};
}
async function front(ticket) {
  const found = Object.entries(await chrome.storage.session.get(null)).find(([k, v]) => /^agent\d+$/.test(k) && v?.ticket === ticket);
  const tab = found && await chrome.tabs.update(+found[0].slice(5), {active: true}).catch(() => null);
  if (tab) await chrome.windows.update(tab.windowId, {focused: true});
  return {ok: !!tab};
}
