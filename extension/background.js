// Opens the panel from the toolbar icon or the small logo on job pages, tells those pages whether it's open, and keeps the setting for showing the logo.
// Chrome stops this file whenever it's idle, so nothing is remembered here: the panel itself is asked whether it's open in a window. No answer means it isn't.
const isOpen = windowId => chrome.runtime.sendMessage({openIn: windowId}).then(yes => !!yes, () => false);
const tellPage = async windowId => { const panel = await isOpen(windowId); for (const tab of await chrome.tabs.query({windowId, active: true})) chrome.tabs.sendMessage(tab.id, {panel}, {frameId: 0}).catch(() => {}); };
chrome.action.onClicked.addListener(tab => chrome.sidePanel.open({windowId: tab.windowId}));
chrome.runtime.onConnect.addListener(port => { const id = +port.name; tellPage(id); port.onDisconnect.addListener(() => tellPage(id)); });  // the panel, for as long as it's open
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (!sender.tab) return;
  if ("page" in m) { isOpen(sender.tab.windowId).then(panel => reply({panel})); return true; }
  // Chrome only allows this right after a press, so nothing is waited for first.
  if (m.open) { chrome.sidePanel.open({windowId: sender.tab.windowId}).then(() => reply({panel: true}), () => reply({panel: false})); return true; }
});
// Selvedge's own Settings page. The manifest lets no other address send these.
chrome.runtime.onMessageExternal.addListener((m, _, reply) => {
  if ("logo" in m) chrome.storage.local.set({off: !m.logo}).then(() => reply({logo: m.logo}));
  else chrome.storage.local.get("off").then(s => reply({logo: !s.off}));
  return true;
});
