// Runs on every page, to tell whether it's about a job. That's worked out here, and nothing about any other page leaves it. On a job page it
// shows Selvedge's small logo at the edge. A press swaps that for the panel (panel.html), which this keeps in the page and tells when the page moves on.
(() => {
  if (globalThis.selvedgePage && globalThis.selvedgeOn?.() || !/html/.test(document.contentType)) return;
  // Where employers take applications. Some of these also run payroll and the like, so those need the right path too.
  const SITES = new RegExp(["\\.myworkday(jobs|site)\\.com/", "(boards|job-boards)(\\.eu)?\\.greenhouse\\.io/", "jobs(\\.eu)?\\.lever\\.co/", "jobs\\.ashbyhq\\.com/", "\\.(successfactors|sapsf)\\.(com|eu)/career", "\\.icims\\.com/jobs", "jobs\\.smartrecruiters\\.com/",
    "jobs\\.jobvite\\.com/", "apply\\.workable\\.com/", "\\.applytojob\\.com/", "\\.oraclecloud\\.com/hcmUI/CandidateExperience", "\\.taleo\\.net/careersection", "\\.csod\\.com/ux/ats", "\\.(ultipro\\.com|ukg\\.net)/.*JobBoard", "careers-page\\.clearcompany\\.com/", "\\.clearcompany\\.com/careers",
    "\\.eightfold\\.ai/careers", "\\.avature\\.net/", "recruitingbypaycor\\.com/", "recruiting\\.paylocity\\.com/", "ats\\.rippling\\.com/", "jobs\\.dayforcehcm\\.com/", "\\.bamboohr\\.com/(careers|jobs)", "\\.breezy\\.hr/", "\\.paycomonline\\.net/.*/ats", "\\.jibeapply\\.com/",
    "(workforcenow|recruiting|myjobs)\\.adp\\.com/.*(recruit|job|apply)", "\\.recruitee\\.com/", "\\.teamtailor\\.com/", "\\.brassring\\.com/", "\\.governmentjobs\\.com/careers", "(www\\.)?amazon\\.jobs/"].map(s => `^([^/]*\\.)?(${s.replace(/^\\\./, "")})`).join("|"), "i");  // each from the start of a name, so evil-amazon.jobs isn't amazon.jobs
  const BOARDS = /^([^/]*\.)?(linkedin\.com\/jobs\/(view\/|.*currentJobId=)|indeed\.com\/(viewjob|.*[?&]vjk=)|joinhandshake\.com\/.*jobs?(-search)?\/\d|glassdoor\.[a-z.]+\/job-listing|jobright\.ai\/jobs\/info)/i;
  const seen = el => { const r = el.getBoundingClientRect(); return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && r.width > 3 && r.height > 3; };
  const auto = name => document.querySelector(`[data-automation-id="${name}"]`), some = what => [...document.querySelectorAll(what)].filter(seen);
  // {kind, key}: kind is create, signIn, form or posting. key changes when the page or its step does. null for a page that isn't about a job.
  function look() {
    const url = location.hostname + location.pathname + location.search, site = SITES.test(url), h2 = site ? [...document.querySelectorAll("[data-automation-id=progressBarActiveStep], h2")].map(e => e.textContent).join().slice(0, 200) : "", is = kind => ({kind, key: `${kind}|${url}|${h2}`});
    if (BOARDS.test(url)) return is("posting");
    const posting = /[?&]gh_jid=\d/.test(url) || [...document.querySelectorAll('script[type="application/ld+json"]')].some(s => /"JobPosting"/.test(s.textContent)) || !!document.querySelector('[itemtype*="schema.org/JobPosting"]');
    const named = /(^|[./-])(careers?|jobs?|recruit\w*|talent|apply|applicants?)([./-]|$)/i.test(location.hostname + location.pathname);
    if (!site && !posting && !named) return null;
    const secrets = some("input[type=password]");
    if (secrets.length) return is(auto("createAccountSubmitButton") || secrets.length > 1 || secrets[0].autocomplete === "new-password" ? "create" : "signIn");
    if (some("[data-automation-id=SignInWithEmailButton]").length) return is("signIn");  // Workday asking which way to sign in
    // The first step can be a single box, such as your email, and later ones only menus and choices.
    if ((site || posting) && /\/(apply\w*|application\w*|job-?application|oneclick-ui)(\/|$)/i.test(location.pathname) && some("input:not([type=hidden], [type=search], [type=submit], [type=button]), select, textarea, [role=combobox], [role=radio], [aria-haspopup=listbox]").some(e => !e.closest("header, nav, footer, [role=search]"))) return is("form");
    const file = !!document.querySelector("input[type=file]"), boxes = some("input:not([type]), input[type=text], input[type=email], input[type=tel], textarea").length;
    if (auto("pageFooterNextButton") || some("iframe").some(f => SITES.test(f.src.replace(/^https:\/\//, "")) && f.offsetHeight > 250) || file && boxes > 1 || (site || posting) && boxes > 3) return is("form");
    return posting || site && /\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}|\/jobs?\/./i.test(location.pathname + location.search) ? is("posting") : null;
  }
  globalThis.selvedgePage = look;
  globalThis.selvedgeBoard = () => BOARDS.test(location.hostname + location.pathname + location.search);
  globalThis.selvedgeKnows = () => SITES.test(location.hostname + location.pathname + location.search);
  // Whether a frame may get answers: part of the page's own site, or a job system above. That goes by its address, since an advert can put anything inside itself.
  globalThis.selvedgeTrusts = (at = location) => !at.ancestorOrigins.length || [...at.ancestorOrigins].every(o => o === at.origin) || SITES.test(at.hostname + at.pathname + at.search);
  globalThis.selvedgeOn = () => !!chrome.runtime?.id;  // false once the extension has been updated, and then a new copy of this takes over
  if (self !== top) return;

  const el = (tag, more = {}, ...kids) => { const e = Object.assign(document.createElement(tag), more); e.append(...kids); return e; };
  // host: the logo. frame: the panel. They're never there together. want: whether the panel was open on the page before this one, once that's known.
  // lost: the page wouldn't show the panel. saved: {off, hidden, top}, see setting.js
  // closed: you shut the panel in this tab, so it doesn't open by itself again.
  let closed = false, host = null, frame = null, now = null, shut = false, lost = false, want, saved = {}, slow;
  const send = async message => { try { return await chrome.runtime.sendMessage(message); } catch {} };
  // A layer above everything else on the page, closed so the page can't reach in. Some pages pull the keyboard back into their own window, so they aren't told about it.
  function layer(css, more = {}) {
    const box = document.createElement("div"), root = box.attachShadow({mode: "closed"}), look = new CSSStyleSheet();
    for (const [k, v] of Object.entries({all: "initial", position: "fixed", margin: "0", padding: "0", border: "0", background: "none", overflow: "visible", "z-index": "2147483647", ...more})) box.style.setProperty(k, v, "important");
    look.replaceSync(css); root.adoptedStyleSheets = [look]; box.addEventListener("focusin", e => e.stopPropagation());
    return [box, root, () => { document.documentElement.append(box); box.popover = "manual"; box.showPopover?.(); }];
  }
  // An application, as opposed to a posting: on a job system known here, its form, or an account it wants first. auto: it can be filled in without a press.
  // Making an account and signing in are always yours to start, so your password never goes into a page only because it opened.
  const applying = (at = now) => !!at && at.kind !== "posting" && saved.auto !== false && !saved.hidden?.includes(location.hostname) && selvedgeKnows() && (at.kind === "form" || /\/apply\b/i.test(location.pathname));
  const told = at => at && {...at, auto: at.kind === "form" && applying(at)};
  function panel(open, still) {
    clearTimeout(slow); frame?.remove(); frame = null; lost = false; want = null;
    if (open) {
      const [box, root, put] = layer(`div { height: 100%; background: #f3f5fc; box-shadow: 0 0 40px #0a10402e, 0 0 8px #0a104014; } iframe { display: block; width: 100%; height: 100%; border: 0; }`, {inset: "0 0 0 auto", width: "min(384px, 100vw)", height: "100%"});
      const inner = el("div", {}, el("iframe", {src: chrome.runtime.getURL("panel.html"), title: "Selvedge", allow: "clipboard-write; local-network-access; loopback-network; local-network"}));
      root.append(inner); put(); frame = box;
      if (!still && !matchMedia("(prefers-reduced-motion: reduce)").matches) inner.animate([{transform: "translateX(60px)", opacity: 0}, {transform: "none", opacity: 1}], {duration: 200, easing: "cubic-bezier(.2, .8, .3, 1)"});
      slow = setTimeout(() => { panel(false); lost = true; draw(); }, 5000);
    }
    draw();
  }
  const LOGO = `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Selvedge" width="32" height="32" viewBox="0 0 16 16"><style>@media (max-width: 20px){.ruler{display:none}}</style><rect width="16" height="16" rx="3.5" fill="#1D2A78"/><path fill="#FFFFFF" fill-rule="evenodd" d="M3.16 7.05L3.38 5.1L7.61 3.25L11.11 3.68L12.5 4.75L12.86 5.65Q12.82 6.16 12.29 6.16H9.99C9.61 5.48 8.93 5.11 8 5.11C6.59 5.11 6.32 6.14 7.54 6.47C9.72 7.06 13 7.26 13 10.29C13 12.57 10.72 14 8.05 14C5.25 14 3 12.79 3 10.72Q3 10 3.6 10H6.06Q6.59 11.14 8.07 11.14C9.5 11.14 9.62 10.08 8.45 9.76C6.41 9.2 3.84 9.22 3.16 7.05Z"/><path fill="#FFC928" fill-rule="evenodd" d="M3.16 7.05C2.37 4.2 4.64 2 8.02 2C10.95 2 13.05 3.44 12.86 5.65C9.91 3.94 4.01 3.55 3.16 7.05Z"/><path fill="#1D2A78" fill-rule="evenodd" class="ruler" d="M5.15 3.34L5.9 3.08L6.28 4.28L5.53 4.54ZM7.6 2.55H8.4V3.98H7.6ZM10.22 3.05L10.97 3.28L10.55 4.57L9.8 4.34Z"/></svg>`, WIDE = 52;
  // Room for whatever else sits at this edge, such as another extension's panel. Its own parts are looked at, since the outer box is often empty.
  const topAt = () => Math.max(12, Math.min(saved.top ?? 200, innerHeight - 170));
  function aside() {
    let right = 0; const y0 = topAt();
    for (let n = 0; n < 3; n++) {
      const x = innerWidth - right - WIDE / 2;
      const taken = [y0, y0 + 24, y0 + 47].map(y => { let hit = document.elementsFromPoint(x, y).find(e => e !== host);
        for (let inner; hit?.shadowRoot && (inner = hit.shadowRoot.elementsFromPoint(x, y).find(e => e.getRootNode() === hit.shadowRoot)); ) hit = inner;
        for (; hit; hit = hit.parentElement || hit.getRootNode().host) if (getComputedStyle(hit).position === "fixed") { const r = hit.getBoundingClientRect(); if (r.width && r.width < innerWidth * .6 && r.right > innerWidth - right - WIDE) return innerWidth - r.left; }
        return 0; });
      const most = Math.max(...taken); if (most <= right) break; right = most + 6;
    }
    return right;
  }
  const place = () => host?.style.setProperty("inset", `${topAt()}px ${aside()}px auto auto`, "important");
  function draw() {
    const gone = !now || shut || frame || want !== null || saved.off || saved.hidden?.includes(location.hostname);
    if (!gone && host?.isConnected && host.lost === lost) return place();  // it's there already
    host?.remove(); host = null;
    if (gone) return;
    const [box, root, put] = layer(`* { box-sizing: border-box; } .all { position: relative; font: 500 13.5px/1.35 "Avenir Next", system-ui, sans-serif; color: #151a30; } button { font: inherit; color: inherit; cursor: pointer; border: 0; padding: 0; background: none; } :focus-visible { outline: 3px solid #ffc928; outline-offset: 1px; }
      .tab { display: flex; height: 48px; min-width: ${WIDE}px; border-radius: 24px 0 0 24px; background: #fff; box-shadow: 0 2px 14px #131c5640; overflow: hidden; } .face { display: grid; place-items: center; width: ${WIDE}px; } .face:hover { background: #f1f4fc; } .face:focus-visible { outline-offset: -3px; border-radius: 24px 0 0 24px; } svg { display: block; width: 32px; height: 32px; }
      .grip { display: grid; place-items: center; width: 0; background: #e7ecf9; cursor: grab; touch-action: none; transition: width .15s; } .grip::before { content: ""; width: 7px; height: 17px; background: radial-gradient(circle, #8b95b8 1.2px, transparent 1.6px) 0 0 / 6px 6px; } .all:hover .grip, .grip:focus-visible, .grip.held { width: 18px; } .grip.held { cursor: grabbing; }
      .shut { position: absolute; z-index: 1; top: -7px; left: -7px; width: 21px; height: 21px; border-radius: 50%; background: #fff; box-shadow: 0 1px 6px #131c5659; display: grid; place-items: center; opacity: 0; } .shut svg { width: 9px; height: 9px; } .all:hover .shut, .shut:focus-visible, .off:focus-within .shut { opacity: 1; }
      .menu { position: absolute; top: 14px; right: calc(100% - 14px); padding-top: 4px; visibility: hidden; opacity: 0; transition: opacity .12s; } .off:hover .menu, .off:focus-within .menu { visibility: visible; opacity: 1; } .menu div { width: max-content; padding: 5px; border-radius: 12px; background: #fff; box-shadow: 0 6px 24px #131c5640; } .menu button { display: block; width: 100%; padding: 9px 12px; border-radius: 8px; text-align: left; } .menu button:hover, .menu button:focus-visible { background: #e7ecf9; color: #1d2a78; }
      p { position: absolute; right: calc(100% + 14px); top: 0; width: 240px; margin: 0; padding: 10px 12px; border-radius: 12px; background: #fff; box-shadow: 0 6px 24px #131c5640; font-size: 12.5px; }`);
    host = box; host.lost = lost;
    const hide = (text, what) => el("button", {type: "button", textContent: text, onclick: what}), keep = more => { Object.assign(saved, more); chrome.storage.local.set(more).catch(() => {}); draw(); };
    const grip = el("button", {className: "grip", type: "button", title: "Drag to move", ariaLabel: "Move Selvedge's logo up or down with the arrow keys"}), moveTo = y => { saved.top = Math.round(Math.max(12, Math.min(y, innerHeight - 170))); place(); };
    let from = null;
    grip.onpointerdown = e => { from = e.clientY - topAt(); grip.setPointerCapture(e.pointerId); grip.classList.add("held"); };
    grip.onpointermove = e => { if (from !== null) moveTo(e.clientY - from); };
    grip.onpointerup = grip.onpointercancel = () => { from = null; grip.classList.remove("held"); keep({top: saved.top}); };
    grip.onkeydown = e => { const by = {ArrowUp: -24, ArrowDown: 24}[e.key]; if (by) { e.preventDefault(); moveTo(topAt() + by); keep({top: saved.top}); } };
    const all = el("div", {className: "all"}, el("div", {className: "tab"}, el("button", {className: "face", type: "button", title: "Open Selvedge", ariaLabel: "Open Selvedge", innerHTML: LOGO, onclick: e => e.isTrusted && panel(true)}), grip),
      el("div", {className: "off"}, el("button", {className: "shut", type: "button", ariaLabel: "Hide Selvedge", innerHTML: '<svg viewBox="0 0 10 10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M1.5 1.5l7 7M8.5 1.5l-7 7"/></svg>'}),
        el("div", {className: "menu"}, el("div", {}, hide("Hide until next visit", () => { shut = true; draw(); }), hide("Hide on this site", () => keep({hidden: [...(saved.hidden || []), location.hostname]})), hide("Hide on all sites", () => keep({off: true}))))),
      ...(lost ? [el("p", {role: "alert"}, "This page won't let Selvedge open here. Use it in a tab of its own instead.")] : []));
    root.append(all); put(); place();
  }
  function check(again) {
    if (!chrome.runtime?.id) { clearInterval(timer); host?.remove(); frame?.remove(); return; }  // the extension was reloaded, and this copy can't reach it any more
    if (document.hidden && !want?.agent) return;  // the agent's window can be behind another. The panel then says it's waiting
    const was = now?.key; now = look();
    // Greenhouse redraws its whole page once, and what's been added goes with it
    if (frame && !frame.isConnected || want?.open && (now || want.doing || want.prep || want.agent) && document.readyState === "complete") return panel(true, true);
    if (now?.key === was && !again && (!host || host.isConnected)) return place();
    if (frame && now?.key !== was) send({beside: told(now)});
    if (!frame && !closed && !lost && !shut && !saved.off && want === null && document.readyState === "complete" && applying()) return panel(true);
    draw();
  }
  chrome.runtime.onMessage.addListener((m, _, reply) => { if (m.ask) reply(told(look())); if ("panel" in m) { closed = !m.panel; panel(m.panel); } if (m.toggle) { closed = !!frame; panel(!frame); reply(!!frame); } if (m.here) clearTimeout(slow); });
  send({entry: true}).then(e => { want = e?.open ? e : null; closed = !!e?.closed; check(true); });
  chrome.storage?.local.get(["off", "hidden", "top", "auto"]).then(s => { saved = s; draw(); });
  chrome.storage?.onChanged.addListener(c => { for (const k in c) saved[k] = c[k].newValue; draw(); });
  document.addEventListener("visibilitychange", () => check(true));
  let sized; addEventListener("resize", () => { clearTimeout(sized); sized = setTimeout(() => check(true), 250); });
  let beat = 0; const timer = setInterval(() => { if (selvedgeKnows() || ++beat % 3 === 0) check(); }, 500);  // these sites change page without loading a new one
  check();
})();
