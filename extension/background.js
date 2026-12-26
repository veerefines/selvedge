// Clicking the icon opens the panel, and is what lets Selvedge read that one tab.
chrome.action.onClicked.addListener(tab => chrome.sidePanel.open({windowId: tab.windowId}));
