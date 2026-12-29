// Runs on every page, to tell whether it's about a job. That's worked out here, and nothing about any other page leaves it. On a job page it
// shows Selvedge's small logo at the edge, which opens the panel. While the panel is open, it reads the job page to say which job it is.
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
    const posting = /[?&]gh_jid=\d/.test(url) || [...document.querySelectorAll('script[type="application/ld+json"]')].some(s => /"JobPosting"/.test(s.textContent)) || !!document.querySelector('[itemtype*="schema.org/JobPosting"]');
    const named = /(^|[./-])(careers?|jobs?|recruit\w*|talent|apply|applicants?)([./-]|$)/i.test(location.hostname + location.pathname);
    if (!site && !posting && !named) return null;
    const secrets = some("input[type=password]");
    if (secrets.length) return is(auto("createAccountSubmitButton") || secrets.length > 1 || secrets[0].autocomplete === "new-password" ? "create" : "signIn");
    const file = !!document.querySelector("input[type=file]"), boxes = some("input:not([type]), input[type=text], input[type=email], input[type=tel], textarea").length;
    if (auto("pageFooterNextButton") || some("iframe").some(f => SITES.test(f.src.replace(/^https:\/\//, "")) && f.offsetHeight > 250) || file && boxes > 1 || (site || posting) && boxes > 3) return is("form");
    return posting || site && /\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}|\/jobs?\/./i.test(location.pathname + location.search) ? is("posting") : null;
  }
  globalThis.selvedgePage = look;
  globalThis.selvedgeBoard = () => BOARDS.test(location.hostname + location.pathname + location.search);
  globalThis.selvedgeKnows = () => SITES.test(location.hostname + location.pathname + location.search);
  // Whether a frame may get answers: part of the page's own site, or a job system above. That goes by its address, since an advert can put anything inside itself.
  globalThis.selvedgeTrusts = (at = location) => !at.ancestorOrigins.length || [...at.ancestorOrigins].every(o => o === at.origin) || SITES.test(at.hostname + at.pathname + at.search);
  if (self !== top) return;

  const el = (tag, more = {}, ...kids) => { const e = Object.assign(document.createElement(tag), more); e.append(...kids); return e; };
  let host = null, now = null, shut = false, panel = false, off = false, lost = false;  // off: turned off in Settings. lost: Chrome didn't open the panel
  const send = async message => { try { return await chrome.runtime.sendMessage(message); } catch {} }, set = open => { if (open) lost = false; if (panel !== open) { panel = open; draw(); } };  // the logo and the panel are never there together
  const LOGO = `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Selvedge" width="32" height="32" viewBox="0 0 16 16"><style>@media (max-width: 20px){.ruler{display:none}}</style><rect width="16" height="16" rx="3.5" fill="#1D2A78"/><path fill="#FFFFFF" fill-rule="evenodd" d="M3.16 7.05L3.38 5.1L7.61 3.25L11.11 3.68L12.5 4.75L12.86 5.65Q12.82 6.16 12.29 6.16H9.99C9.61 5.48 8.93 5.11 8 5.11C6.59 5.11 6.32 6.14 7.54 6.47C9.72 7.06 13 7.26 13 10.29C13 12.57 10.72 14 8.05 14C5.25 14 3 12.79 3 10.72Q3 10 3.6 10H6.06Q6.59 11.14 8.07 11.14C9.5 11.14 9.62 10.08 8.45 9.76C6.41 9.2 3.84 9.22 3.16 7.05Z"/><path fill="#FFC928" fill-rule="evenodd" d="M3.16 7.05C2.37 4.2 4.64 2 8.02 2C10.95 2 13.05 3.44 12.86 5.65C9.91 3.94 4.01 3.55 3.16 7.05Z"/><path fill="#1D2A78" fill-rule="evenodd" class="ruler" d="M5.15 3.34L5.9 3.08L6.28 4.28L5.53 4.54ZM7.6 2.55H8.4V3.98H7.6ZM10.22 3.05L10.97 3.28L10.55 4.57L9.8 4.34Z"/></svg>`, WIDE = 52;  // drawn here, since a page can't load it from the extension
  // Room for whatever else sits at this edge, such as another extension's panel. Its own parts are looked at, since the outer box is often empty.
  function aside() {
    let right = 0;
    for (let n = 0; n < 3; n++) {
      const x = innerWidth - right - WIDE / 2;
      const taken = [200, 224, 247].map(y => { let hit = document.elementsFromPoint(x, y).find(e => e !== host);
        for (let inner; hit?.shadowRoot && (inner = hit.shadowRoot.elementsFromPoint(x, y).find(e => e.getRootNode() === hit.shadowRoot)); ) hit = inner;
        for (; hit; hit = hit.parentElement || hit.getRootNode().host) if (getComputedStyle(hit).position === "fixed") { const r = hit.getBoundingClientRect(); if (r.width && r.width < innerWidth * .6 && r.right > innerWidth - right - WIDE) return innerWidth - r.left; }
        return 0; });
      const most = Math.max(...taken); if (most <= right) break; right = most + 6;
    }
    return right;
  }
  const place = () => host?.style.setProperty("inset", `200px ${aside()}px auto auto`, "important");
  function draw() {
    host?.remove(); host = null;
    if (!now || shut || panel || off) return;
    host = document.createElement("div");
    for (const [k, v] of Object.entries({all: "initial", position: "fixed", margin: "0", padding: "0", border: "0", background: "none", overflow: "visible", "z-index": "2147483647"})) host.style.setProperty(k, v, "important");
    const root = host.attachShadow({mode: "closed"}), look = new CSSStyleSheet();  // closed, so the page can't press the button
    look.replaceSync(`div { position: relative; width: ${WIDE}px; } button { font: inherit; cursor: pointer; border: 0; padding: 0; } :focus-visible { outline: 3px solid #ffc928; outline-offset: 2px; }
      .open { display: grid; place-items: center; width: ${WIDE}px; height: 48px; border-radius: 14px 0 0 14px; background: #fff; border: 1px solid #dfe4f5; border-right: 0; box-shadow: 0 3px 14px #0004; } .open:hover { background: #f1f4fc; } svg { display: block; width: 30px; height: 30px; }
      .shut { position: absolute; top: -9px; left: -9px; width: 22px; height: 22px; border-radius: 50%; background: #1d2a78; color: #fff; font: 700 14px/1 system-ui, sans-serif; opacity: 0; } div:hover .shut, .shut:focus-visible { opacity: 1; }
      p { position: absolute; right: ${WIDE + 10}px; top: 0; width: 230px; margin: 0; padding: 10px 12px; border-radius: 12px; background: #fff; color: #151a30; border: 1px solid #dfe4f5; box-shadow: 0 3px 14px #0004; font: 12.5px/1.45 system-ui, sans-serif; }`);
    root.adoptedStyleSheets = [look];
    root.append(el("div", {}, el("button", {className: "open", title: "Open Selvedge", ariaLabel: "Open Selvedge", onclick: async e => { if (!e.isTrusted) return; const opened = send({open: true}); set(true); if (!(await Promise.race([opened, new Promise(r => setTimeout(r, 4000))]))?.panel) { lost = true; set(false); } }, innerHTML: LOGO}),
      el("button", {className: "shut", title: "Hide on this page", ariaLabel: "Hide Selvedge on this page", onclick: () => { shut = true; draw(); }}, "×"),
      // Chrome can leave an extension half-loaded after an update, and then a press would do nothing at all.
      ...(lost ? [el("p", {role: "alert"}, "Chrome didn't open Selvedge. Press reload on Selvedge in chrome://extensions, then reload this page. If that doesn't help, restart Chrome.")] : [])));
    document.documentElement.append(host);
    host.popover = "manual"; host.showPopover?.(); place();  // above everything else on the page
  }
  async function check(again) {
    if (!chrome.runtime?.id) { clearInterval(timer); host?.remove(); return; }  // the extension was reloaded, and this copy can't reach it any more
    if (document.hidden) return;
    const was = now?.key; now = look();
    if (now?.key === was && !again && (!host || host.isConnected)) return place();  // Greenhouse redraws its whole page once, and the logo goes with it
    if (now || was) panel = !!(await send({page: now}))?.panel;
    draw();
  }
  chrome.runtime.onMessage.addListener((m, _, reply) => { if (m.ask) reply(look()); if ("panel" in m) set(m.panel); });
  chrome.storage?.local.get("off").then(s => { off = !!s.off; draw(); });
  chrome.storage?.onChanged.addListener(c => { if (c.off) { off = !!c.off.newValue; draw(); } });
  document.addEventListener("visibilitychange", () => check(true));
  let sized; addEventListener("resize", () => { clearTimeout(sized); sized = setTimeout(() => check(true), 250); });  // opening or closing the panel changes the page's width, however it was done
  const timer = setInterval(check, 1500);  // these sites change page without loading a new one
  check();
})();
