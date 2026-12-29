// Little happens here on purpose. Chrome stops this file when it's idle, and after an update it can keep running an old copy of it.
// So the logo opens the panel itself (logo.js), and the panel tells pages when it's open (panel.js).
chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true});
// Pages that were open before an install or an update get the logo too, without having to be reloaded.
chrome.runtime.onInstalled.addListener(async () => {
  for (const tab of await chrome.tabs.query({url: "https://*/*"})) if (!tab.discarded) chrome.scripting.executeScript({target: {tabId: tab.id, allFrames: true}, files: ["card.js"]}).catch(() => {});
});
// Selvedge's own Settings page. The manifest lets no other address send these.
importScripts("setting.js");
chrome.runtime.onMessageExternal.addListener((m, _, reply) => { setting(m).then(reply); return true; });
