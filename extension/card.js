// Runs on every page, to tell whether it's about a job. That's worked out here, and nothing about the page leaves it. On a job page it
// shows a small card with one button. Only pressing that lets the panel read the page.
(() => {
  if (globalThis.selvedgePage || !/html/.test(document.contentType)) return;
  // Where employers take applications. Some of these also run payroll and the like, so those need the right path too.
  const SITES = new RegExp(["\\.myworkday(jobs|site)\\.com/", "(boards|job-boards)(\\.eu)?\\.greenhouse\\.io/", "jobs(\\.eu)?\\.lever\\.co/", "jobs\\.ashbyhq\\.com/", "\\.(successfactors|sapsf)\\.(com|eu)/career", "\\.icims\\.com/jobs", "jobs\\.smartrecruiters\\.com/",
    "jobs\\.jobvite\\.com/", "apply\\.workable\\.com/", "\\.applytojob\\.com/", "\\.oraclecloud\\.com/hcmUI/CandidateExperience", "\\.taleo\\.net/careersection", "\\.csod\\.com/ux/ats", "\\.(ultipro\\.com|ukg\\.net)/.*JobBoard", "careers-page\\.clearcompany\\.com/", "\\.clearcompany\\.com/careers",
    "\\.eightfold\\.ai/careers", "\\.avature\\.net/", "recruitingbypaycor\\.com/", "recruiting\\.paylocity\\.com/", "ats\\.rippling\\.com/", "jobs\\.dayforcehcm\\.com/", "\\.bamboohr\\.com/(careers|jobs)", "\\.breezy\\.hr/", "\\.paycomonline\\.net/.*/ats", "\\.jibeapply\\.com/",
    "(workforcenow|recruiting)\\.adp\\.com/.*(recruit|job)", "\\.recruitee\\.com/", "\\.teamtailor\\.com/", "\\.brassring\\.com/", "\\.governmentjobs\\.com/careers", "(www\\.)?amazon\\.jobs/"].map(s => `^([^/]*\\.)?(${s.replace(/^\\\./, "")})`).join("|"), "i");  // each from the start of a name, so evil-amazon.jobs isn't amazon.jobs
  const BOARDS = /^([^/]*\.)?(linkedin\.com\/jobs\/(view\/|.*currentJobId=)|indeed\.com\/(viewjob|.*[?&]vjk=)|joinhandshake\.com\/.*jobs?(-search)?\/\d|glassdoor\.[a-z.]+\/job-listing|jobright\.ai\/jobs\/info)/i;
  const seen = el => { const r = el.getBoundingClientRect(); return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && r.width > 3 && r.height > 3; };
  const auto = name => document.querySelector(`[data-automation-id="${name}"]`), some = what => [...document.querySelectorAll(what)].filter(seen);
  // {kind, key}: kind is create, signIn, form or posting. key changes when the page or its step does. null for a page that isn't about a job.
  function look() {
    const url = location.hostname + location.pathname + location.search, site = SITES.test(url), h2 = site ? [...document.querySelectorAll("h2")].map(e => e.textContent).join().slice(0, 200) : "", is = kind => ({kind, key: `${kind}|${url}|${h2}`});
    if (BOARDS.test(url)) return is("posting");
    const posting = /[?&]gh_jid=\d/.test(url) || [...document.querySelectorAll('script[type="application/ld+json"]')].some(s => /"JobPosting"/.test(s.textContent));
    const named = /(^|[./-])(careers?|jobs?|recruit\w*|talent|apply|applicants?)([./-]|$)/i.test(location.hostname + location.pathname);
    if (!site && !posting && !named) return null;
    const secrets = some("input[type=password]");
    if (secrets.length) return is(auto("createAccountSubmitButton") || secrets.length > 1 || secrets[0].autocomplete === "new-password" ? "create" : "signIn");
    const file = !!document.querySelector("input[type=file]"), boxes = some("input:not([type]), input[type=text], input[type=email], input[type=tel], textarea").length;
    if (auto("pageFooterNextButton") || some("iframe").some(f => SITES.test(f.src.replace(/^https:\/\//, "")) && f.offsetHeight > 250) || file && boxes > 1 || (site || posting) && boxes > 3) return is("form");
    return posting || site && /\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}|\/jobs?\/./i.test(location.pathname + location.search) ? is("posting") : null;
  }
  globalThis.selvedgePage = look;
  globalThis.selvedgeKnows = () => SITES.test(location.hostname + location.pathname + location.search);
  // Whether a frame may get answers: part of the page's own site, or a job system above. That goes by its address, since an advert can put anything inside itself.
  globalThis.selvedgeTrusts = (at = location) => !at.ancestorOrigins.length || [...at.ancestorOrigins].every(o => o === at.origin) || SITES.test(at.hostname + at.pathname + at.search);
  if (self !== top) return;

  const SAY = {create: ["This employer needs an account", "Create account & autofill"], signIn: ["Sign in to apply", "Sign in & autofill"], form: ["Application form", "Autofill"], posting: ["Job posting", "Tailor my resume"]};
  const el = (tag, text, more = {}) => Object.assign(document.createElement(tag), {textContent: text, ...more});
  let host = null, now = null, shut = false, panel = false;
  const send = message => chrome.runtime.sendMessage(message).catch(() => {});
  function draw() {
    host?.remove(); host = null;
    if (!now || shut || panel) return;
    host = document.createElement("div");
    for (const [k, v] of Object.entries({all: "initial", position: "fixed", inset: "88px 16px auto auto", margin: "0", padding: "0", border: "0", background: "none", overflow: "visible", "z-index": "2147483647"})) host.style.setProperty(k, v, "important");
    const root = host.attachShadow({mode: "closed"}), look = new CSSStyleSheet();  // closed, so the page can't press the button or read the card
    look.replaceSync(`section { width: 248px; box-sizing: border-box; padding: 10px 12px 12px; border-radius: 14px; background: #fff; color: #151a30; border: 1px solid #dfe4f5; font: 12.5px/1.4 "Avenir Next", Avenir, system-ui, sans-serif; box-shadow: 0 8px 30px #0005; }
      header { display: flex; align-items: center; } b { font-size: 14px; } p { margin: 0 0 9px; color: #4d5678; } button { font: inherit; cursor: pointer; border: 0; } :focus-visible { outline: 3px solid #1d2a78; outline-offset: 2px; }
      .go { width: 100%; padding: 9px; border-radius: 10px; background: #ffc928; color: #151a30; font-weight: 700; font-size: 14px; } .go:hover { filter: brightness(1.06); } .shut { margin-left: auto; background: none; color: #4d5678; font-size: 20px; line-height: 1; padding: 4px 6px; }`);
    root.adoptedStyleSheets = [look];
    const card = el("section", ""), top = el("header", ""), [what, does] = SAY[now.kind];
    card.setAttribute("aria-label", "Selvedge"); top.append(el("b", "Selvedge"), el("button", "×", {className: "shut", ariaLabel: "Hide Selvedge on this page", onclick: () => { shut = true; draw(); }}));
    card.append(top, el("p", what), el("button", does, {className: "go", onclick: e => {
      // Only a real press on a card that can be seen, so a page can't trick a press out of someone or make one itself.
      if (!e.isTrusted || !host.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) || e.detail && document.elementFromPoint(e.clientX, e.clientY) !== host) return;
      send({press: now.kind}); }}));
    root.append(card); document.documentElement.append(host);
    host.popover = "manual"; host.showPopover?.();  // above everything else on the page
  }
  async function check(again) {
    if (!chrome.runtime?.id) { clearInterval(timer); host?.remove(); return; }  // the extension was reloaded, and this copy can't reach it any more
    if (document.hidden) return;
    const was = now?.key; now = look();
    if (now?.key === was && !again && (!host || host.isConnected)) return;  // Greenhouse redraws its whole page once, and the card goes with it
    if (now || was) panel = !!(await send({page: now}))?.panel;
    draw();
  }
  chrome.runtime.onMessage.addListener((m, _, reply) => { if (m.ask) reply(look()); if ("panel" in m) { panel = m.panel; draw(); } });
  document.addEventListener("visibilitychange", () => check(true));
  const timer = setInterval(check, 1500);  // these sites change page without loading a new one
  check();
})();
