// Opens the panel from the toolbar icon or the card, and tells the cards whether it's open, so there's only ever one of the two.
const open = new Map();  // {window: the panel's port}
let pressed = null;  // what the card's button was pressed for, until the panel it opened asks
chrome.action.onClicked.addListener(tab => chrome.sidePanel.open({windowId: tab.windowId}));
const tellCard = async (windowId, panel) => { for (const tab of await chrome.tabs.query({windowId, active: true})) chrome.tabs.sendMessage(tab.id, {panel}, {frameId: 0}).catch(() => {}); };
chrome.runtime.onConnect.addListener(port => {
  const id = +port.name;
  open.set(id, port); tellCard(id, true);
  port.onDisconnect.addListener(() => { open.delete(id); tellCard(id, false); });
});
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (m.pressed) { reply(pressed); pressed = null; }
  if (!sender.tab) return;
  if ("page" in m) reply({panel: open.has(sender.tab.windowId)});
  if (m.press) {
    const press = {tab: sender.tab.id, kind: m.press}, port = open.get(sender.tab.windowId);
    if (port) return port.postMessage(press);
    pressed = press; chrome.sidePanel.open({windowId: sender.tab.windowId});  // Chrome only allows this right after a press, so nothing is waited for first
  }
});
