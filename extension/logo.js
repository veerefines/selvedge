// The part of the logo that takes the press. It belongs to the extension, not the page, so it can open the panel straight away:
// Chrome only allows that right after a press, and passing it on through the background part can fail.
chrome.tabs.getCurrent().then(tab => {
  const tell = message => chrome.tabs.sendMessage(tab.id, message, {frameId: 0}).catch(() => {});
  document.querySelector("button").onclick = e => { if (e.isTrusted) chrome.sidePanel.open({windowId: tab.windowId}).then(() => tell({panel: true}), () => tell({lost: true})); };
  document.onmouseenter = () => tell({over: true}); document.onmouseleave = () => tell({over: false});  // the page can't tell when the mouse is in here
});
