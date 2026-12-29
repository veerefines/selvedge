// Where the logo shows. off: hidden everywhere. hidden: the sites it's hidden on. Used by the background part and the panel.
const setting = async m => {
  if ("logo" in m) await chrome.storage.local.set({off: !m.logo});
  if (m.show) { const {hidden = []} = await chrome.storage.local.get("hidden"); await chrome.storage.local.set({hidden: hidden.filter(site => site !== m.show)}); }
  const {off, hidden = []} = await chrome.storage.local.get(["off", "hidden"]);
  return {logo: !off, hidden};
};
