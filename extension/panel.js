// The panel shows Selvedge itself, so its jobs and versions are the same everywhere. This file only hands over the page
// you ask it to read, and never sees your resumes.
const APP = "http://127.0.0.1:5050", $ = id => document.getElementById(id);
let waiting;

function connect() {
  $("off").hidden = true; $("app").hidden = false;
  $("app").src = APP + "/";
  clearTimeout(waiting);
  waiting = setTimeout(() => { $("off").hidden = false; $("app").hidden = $("top").hidden = true; }, 6000);
}
addEventListener("message", e => {
  if (e.origin !== APP || e.source !== $("app").contentWindow ) return;
  if (e.data === "prep" || e.data === "job") { $("use").textContent = e.data === "prep" ? "Add this page to my prep" : "Tailor for this page"; return; }
  if (e.data !== "ready") return;
  clearTimeout(waiting);
  $("top").hidden = $("app").hidden = false; $("off").hidden = true;
});
$("again").onclick = connect;

// Runs in the page: what you selected, if it's long enough to be a posting, or else everything on it.
function read() {
  const chosen = String(getSelection()).trim();
  return {url: location.href, title: document.title, text: chosen.length > 300 ? chosen : document.body.innerText};
}
$("use").onclick = async () => {
  $("note").textContent = "";
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  try {
    const [{result}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: read});
    $("app").contentWindow.postMessage(result, APP);
  } catch {
    $("note").textContent = "Click the Selvedge icon in the toolbar first, so it may read this page. Browser pages and the Chrome Web Store can't be read.";
  }
};
connect();
