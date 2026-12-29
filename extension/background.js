// Opens the panel from the toolbar icon or the small logo on job pages, tells those pages whether it's open, and keeps the setting for showing the logo.
const open = new Map();  // {window: the panel's port}
chrome.action.onClicked.addListener(tab => chrome.sidePanel.open({windowId: tab.windowId}));
const tellPage = async (windowId, panel) => { for (const tab of await chrome.tabs.query({windowId, active: true})) chrome.tabs.sendMessage(tab.id, {panel}, {frameId: 0}).catch(() => {}); };
chrome.runtime.onConnect.addListener(port => {
  const id = +port.name;
  open.set(id, port); tellPage(id, true);
  port.onDisconnect.addListener(() => { open.delete(id); tellPage(id, false); });
});
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (!sender.tab) return;
  if ("page" in m) reply({panel: open.has(sender.tab.windowId)});
  if (m.open) chrome.sidePanel.open({windowId: sender.tab.windowId});  // Chrome only allows this right after a press, so nothing is waited for first
});
// Selvedge's own Settings page. The manifest lets no other address send these.
chrome.runtime.onMessageExternal.addListener((m, _, reply) => {
  if ("logo" in m) chrome.storage.local.set({off: !m.logo}).then(() => reply({logo: m.logo}));
  else chrome.storage.local.get("off").then(s => reply({logo: !s.off}));
  return true;
});
