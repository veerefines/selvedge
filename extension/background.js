// Little happens here on purpose, since Chrome stops this file when it's idle. The logo opens the panel without it (card.js).
const APP = "http://127.0.0.1:5050";
importScripts("setting.js");
const giveCard = tab => chrome.scripting.executeScript({target: {tabId: tab, allFrames: true}, files: ["card.js"]});
// Pages that were open before an install or an update get the logo too, without having to be reloaded.
chrome.runtime.onInstalled.addListener(async () => { for (const tab of await chrome.tabs.query({url: "https://*/*"})) if (!tab.discarded) giveCard(tab.id).catch(() => {}); });
// The icon in Chrome's toolbar. A page that can't hold the panel, such as a new tab, gets Selvedge in a tab instead.
chrome.action.onClicked.addListener(async tab => {
  const press = () => chrome.tabs.sendMessage(tab.id, {toggle: true}, {frameId: 0});
  try { if (await press().catch(() => giveCard(tab.id).then(press)) === false) { chrome.storage.session.remove("prep"); chrome.storage.session.set({[tab.id]: {closed: true}}); } } catch { chrome.tabs.create({url: APP}); }
});
// The panel is part of the page, so it goes when the page does. What's noted here, by tab, brings it back on the next one.
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (!m.entry) return;
  chrome.storage.session.get([String(sender.tab.id), "agent" + sender.tab.id, "prep"]).then(s => reply({...s[sender.tab.id], prep: !!s.prep, agent: !!s["agent" + sender.tab.id]})); return true;
});
chrome.tabs.onCreated.addListener(async tab => { const from = String(tab.openerTabId), s = await chrome.storage.session.get([from, "agent" + from]); if (s[from]?.open) chrome.storage.session.set({[tab.id]: {open: true}});
  if (s["agent" + from] && (s["agent" + from].adrift || s[from]?.doing?.kind === "apply")) { await chrome.storage.session.set({["agent" + tab.id]: {ticket: s["agent" + from].ticket}}); chrome.storage.session.remove("agent" + from); } });  // Apply opened the form in a tab of its own, so the agent's job goes there
chrome.tabs.onRemoved.addListener(tab => chrome.storage.session.remove([String(tab), "agent" + tab]));
// Selvedge's own Settings page. The manifest lets no other address send these.
chrome.runtime.onMessageExternal.addListener((m, {tab}, reply) => { setting(m, tab).then(reply); return true; });
