// Where the logo shows, and whether an application is filled in as soon as it opens (auto, unless it's false). off: hidden everywhere. hidden: the sites it's hidden on. Used by the background part and the panel.
// agent: a job for the agent to open, {url, ticket}. front: the ticket of one whose tab should come to the front.
const setting = async m => {
  if (m.agent) return opened(m.agent);
  if (m.front) return front(m.front);
  if ("logo" in m) await chrome.storage.local.set({off: !m.logo});
  if ("auto" in m) await chrome.storage.local.set({auto: !!m.auto});
  if (m.show) { const {hidden = []} = await chrome.storage.local.get("hidden"); await chrome.storage.local.set({hidden: hidden.filter(site => site !== m.show)}); }
  const {off, hidden = [], auto} = await chrome.storage.local.get(["off", "hidden", "auto"]);
  return {logo: !off, hidden, auto: auto !== false, agent: true};
};
// The agent works in a window of its own, a tab for each job, so nothing half filled in is ever left for the next one.
async function opened({url, ticket}) {
  if (!/^https:\/\/[^/]/.test(url)) return {ok: false};
  const all = await chrome.storage.session.get(null);
  let tab = all.agentWindow && await chrome.tabs.create({windowId: all.agentWindow, url: "about:blank"}).catch(() => null);
  if (!tab) { const made = await chrome.windows.create({url: "about:blank", width: 1280, height: 920, focused: true}); tab = made.tabs[0]; await chrome.storage.session.set({agentWindow: made.id}); }
  await chrome.storage.session.set({["agent" + tab.id]: {ticket}, [tab.id]: {open: true}});  // before the page loads, since it asks for this
  await chrome.tabs.update(tab.id, {url});
  for (const [k, v] of Object.entries(all)) if (v?.sent && /^agent\d+$/.test(k)) chrome.tabs.remove(+k.slice(5)).catch(() => {});  // what's sent needs no tab
  return {ok: true};
}
async function front(ticket) {
  const found = Object.entries(await chrome.storage.session.get(null)).find(([k, v]) => /^agent\d+$/.test(k) && v?.ticket === ticket);
  const tab = found && await chrome.tabs.update(+found[0].slice(5), {active: true}).catch(() => null);
  if (tab) await chrome.windows.update(tab.windowId, {focused: true});
  return {ok: !!tab};
}
