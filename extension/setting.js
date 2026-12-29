// Where the logo shows, and whether an application is filled in as soon as it opens (auto, unless it's false). off: hidden everywhere. hidden: the sites it's hidden on. Used by the background part and the panel.
const setting = async m => {
  if ("logo" in m) await chrome.storage.local.set({off: !m.logo});
  if ("auto" in m) await chrome.storage.local.set({auto: !!m.auto});
  if (m.show) { const {hidden = []} = await chrome.storage.local.get("hidden"); await chrome.storage.local.set({hidden: hidden.filter(site => site !== m.show)}); }
  const {off, hidden = [], auto} = await chrome.storage.local.get(["off", "hidden", "auto"]);
  return {logo: !off, hidden, auto: auto !== false};
};
