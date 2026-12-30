// Runs in the page when you press a button to fill it in, or by itself on a job system's application form. It lists the questions, and puts in your saved answers.
// It leaves alone whatever already has one, except a country that isn't yours.
// It can also make your account, sign in, go to the next step and send the application, each only when you press the button that says so.
globalThis.selvedge ??= (() => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  // Until the page has stopped adding things, so nothing waits longer than it has to.
  const quiet = (still = 200, most = 1500) => new Promise(done => { let t; const end = () => { clearTimeout(t); clearTimeout(cap); eyes.disconnect(); done(); }, cap = setTimeout(end, most), eyes = new MutationObserver(() => { clearTimeout(t); t = setTimeout(end, still); });
    eyes.observe(document, {childList: true, subtree: true}); t = setTimeout(end, still); });
  const until = async (ok, most = 400) => { for (let n = 0; n < most / 20 && !ok(); n++) await wait(20); return !!ok(); };
  const tidy = t => t.replace(/[*✱]/g, " ").replace(/\s+/g, " ").trim(), same = t => tidy(t).replace(/’/g, "'").toLowerCase();
  const all = (what, root = document) => [...root.querySelectorAll(what), ...[...root.querySelectorAll("*")].filter(e => e.shadowRoot).flatMap(e => all(what, e.shadowRoot))];
  // Only what a person can see. A page could hide extra fields to collect more than it shows.
  const seen = el => { const r = el.getBoundingClientRect(); return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && r.width > 3 && r.height > 3 && r.right + scrollX > 0 && r.bottom + scrollY > 0; };
  const up = (el, n) => { for (; n && el.parentElement; n--) el = el.parentElement; return el; };
  const byId = (el, ids) => (ids || "").split(/\s+/).map(id => id && el.getRootNode().getElementById(id)).filter(Boolean);
  const CONTROLS = "input, select, textarea, button, script, style, [role=listbox], [role=option], [role=combobox]";
  // An element's own words, without those of the controls and anything in `not`.
  const VALUE = "[class*=single-value i], [class*=singleValue i], [class*=placeholder i]:not(label, label *)";  // what a menu shows as picked
  function words(el, not = []) {
    const out = [], walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) { const p = walk.currentNode.parentElement; if (p.checkVisibility({checkVisibilityCSS: true}) && !(p.closest(CONTROLS) && el.contains(p.closest(CONTROLS))) && !(p.closest(VALUE) && el.contains(p.closest(VALUE)) && p.closest(VALUE) !== el) && !not.some(n => n.contains(p))) out.push(walk.currentNode.data); }
    return tidy(out.join(" "));
  }
  // Goes outwards from the control until there's some text, stopping where another question's control begins.
  // Some repeat the question in front of every choice.
  function apart(texts) {
    const all = texts.map(t => t.split(" ")); let n = 0; while (all.every(w => n < w.length - 1 && w[n] === all[0][n])) n++;
    return all.length > 1 && all[0].slice(0, n).join(" ").length > 15 ? all.map(w => w.slice(n).join(" ")) : texts;
  }
  function around(els, not = []) {
    for (let box = els[0].parentElement, n = 0; box && n < 7; box = box.parentElement, n++) {
      if (!els.every(e => box.contains(e))) continue;
      if ([...box.querySelectorAll("input:not([type=hidden]), select, textarea")].some(e => !els.includes(e) && !els.some(x => x.contains(e) || x.parentElement.contains(e)) && seen(e))) return "";
      const names = not.length ? [] : box.querySelectorAll("label"), t = names.length === 1 && words(names[0]) || words(box, not);  // without the small print under it
      if (t && !/^\W*(optional|required)\W*$/i.test(t)) return t;
    }
    return "";
  }
  const part = el => byId(el, el.getAttribute("aria-labelledby")).map(e => words(e)).filter(Boolean).join(" ") || [...(el.labels || [])].map(l => words(l)).filter(Boolean).join(" ") || tidy(el.getAttribute("aria-label") || "")
    || around([el]) || tidy(el.placeholder || "") || el.name || "";
  // "Job Title" means little when there are three jobs, and "Month" nothing at all, so the names of the blocks they're in go first.
  const block = el => { for (let g = el.parentElement?.closest("[role=group]"); g; g = g.parentElement?.closest("[role=group]")) { const t = byId(g, g.getAttribute("aria-labelledby")).map(e => words(e)).join(" "); if (/^\D+ \d+$/.test(t)) return t + ": "; } return ""; };
  function label(el) {
    let t = part(el); const now = el.matches("button") ? tidy(el.innerText) : "";  // some name a menu together with what's picked in it
    if (now && t.length > now.length && t.endsWith(now)) t = t.slice(0, -now.length).trim();
    t = t.replace(/(?<=\S)\s*[-–—]*\s*(select|choose)( one| an option)?\s*[-–—.…]*$/i, "");
    if (/^(month|day|year)$/i.test(t)) { const box = el.closest("fieldset, [data-automation-id^=formField]"), name = box && words(box.querySelector("legend, label") || document.createElement("i")); if (name && name !== t) t = `${name} ${t}`; }
    return t && block(el) + t;
  }
  // Whether the form says a question has to be answered, and any small print under it.
  const star = e => /[*✱]|\(required\)/i.test(e.innerText) || /(^|[_-])required/i.test(e.className) || !!e.querySelector('img[alt="*"], img[alt="required" i]');  // some draw the star as a picture
  function needed(el) {
    if (el.required || el.getAttribute("aria-required") === "true") return true;
    const several = /radio|checkbox|file/.test(el.type || el.role), same = x => x === el || el.name && x.name === el.name || up(el, 1).contains(x);
    if (!several) { const names = [...(el.labels || []), ...byId(el, el.getAttribute("aria-labelledby"))]; if (names.length) return names.some(star); }
    // The question's own name is further out, past the choices or the Attach button.
    for (let box = el.parentElement, n = 0; box && n < 8 && all("input:not([type=hidden]), select, textarea", box).every(same); box = box.parentElement, n++)
      if (star(box) || [...box.querySelectorAll("label, legend")].some(e => star(e) && !(e.control && same(e.control) && el.type === "checkbox"))) return true;
    return false;
  }
  const hint = el => byId(el, el.getAttribute("aria-describedby")).filter(seen).map(e => tidy(e.innerText)).join(" ").slice(0, 300);
  // The button often only says "Attach", with what to attach further out.
  function fileLabel(el) {
    const what = /resume|résumé|\bcv\b|cover|transcript|portfolio/i;
    if (el.closest("[data-automation-id=resumeUpload]")) return "Resume/CV";
    let t = label(el); if (t.length > 150) t = "File";  // it ran on into the rest of the form
    for (let box = el.parentElement, n = 0; !what.test(t) && box && n < 7 && all("input[type=file]", box).length === 1 && words(box).length < 300; box = box.parentElement, n++) if (what.test(words(box))) t = words(box);
    const short = t.replace(/(?<=.)\b(attach|enter manually|accepted file types|drop your|upload an?|upload your|choose an?|choose file|no file (selected|chosen)|drag)\b.*$/i, "").trim();
    return (what.test(t) && !what.test(short) ? t : short).slice(0, 80);
  }
  // Some sites take the file, then empty the box or draw a new one, and only show the file's name.
  const rim = el => { let box = el; for (let n = 0; n < 7 && box.parentElement && box !== document.body && all("input:not([type=hidden]), select, textarea", box.parentElement).every(x => x === el); n++) box = box.parentElement; return box; };
  const own = el => tidy([...(el.labels || [])].map(l => l.innerText).join(" ") || el.getAttribute("aria-label") || byId(el, el.getAttribute("aria-labelledby")).map(e => e.innerText).join(" ") || (el.matches("input") ? el.value : el.innerText));

  // ---- menus made from other elements, such as react-select ----
  const control = el => el.matches("button") ? el : el.closest("[class*=control i]") || el;
  const said = el => tidy(el.innerText || el.textContent);  // a menu that's still fading in has no innerText yet
  const press = el => { for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) el.dispatchEvent(new (type.startsWith("p") ? PointerEvent : MouseEvent)(type, {bubbles: true, cancelable: true, composed: true, button: 0})); };
  const holder = el => el.hasAttribute("aria-expanded") ? el : el.closest("[aria-haspopup=listbox]") || el;  // the part that says whether its menu is open can be around the box
  const opened = el => holder(el).getAttribute("aria-expanded") === "true";
  const listed = el => { const mine = [...new Set([el, holder(el)])].flatMap(e => byId(e, e.getAttribute("aria-controls") || e.getAttribute("aria-owns"))).flatMap(l => l.matches("[role=option]") ? l : l.querySelector("[role=option]") ? [...l.querySelectorAll("[role=option]")] : l.matches("[role=list]") ? [...l.querySelectorAll("[role=listitem], [class*=ListItem]")] : []);
    return mine.length ? mine : opened(el) ? [...document.querySelectorAll("[role=listbox] [role=option]:not([data-automation-id=selectedItem])")].filter(seen) : []; };
  const key = (el, key) => { for (const type of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(type, {key, code: key, keyCode: {Enter: 13, Escape: 27}[key], which: {Enter: 13, Escape: 27}[key], bubbles: true, cancelable: true})); };
  async function open(el) {
    if (!opened(el)) press(control(el));  // the whole click, since some open on the press and Greenhouse on the release
    // BambooHR's only open for the keyboard. A made-up key press does nothing by itself, so it can't send the form.
    if (!await until(() => listed(el).length || opened(el), el.matches("input") ? 400 : 150) && el.matches("button")) { el.focus({preventScroll: true}); await wait(80); if (!opened(el)) key(el, "Enter"); await until(() => listed(el).length, 1000); }
    if (opened(el)) await until(() => listed(el).length, 1200);  // its choices are still coming
    return listed(el);
  }
  const close = el => { if (opened(el)) key(el, "Escape"); if (opened(el) && !el.matches("input")) press(control(el)); if (opened(el) && document.activeElement !== el) key(document.activeElement, "Escape"); el.blur(); if (opened(el)) press(document.body); };
  // Workday's search boxes keep what's picked beside the box, and only search once Enter is pressed.
  const PROMPT = "[data-automation-id=searchBox], [data-uxi-widget-type=selectinput]", picked = el => el.closest("[data-automation-id=multiSelectContainer], [data-automation-id^=formField]")?.querySelector("[data-automation-id=selectedItem]");
  const prompts = () => [...document.querySelectorAll("[data-automation-id=promptOption]")].filter(x => seen(x) && !x.closest("[data-automation-id=selectedItem]")).map(x => ({x: x.closest("[role=option], [data-automation-id=promptLeafNode]") || x, text: x.dataset.automationLabel || x.innerText, on: x.closest("[data-automation-checked]")?.dataset.automationChecked === "Checked" || x.closest("[role=option]")?.getAttribute("aria-selected") === "true"}));
  async function prompt(el, v, near) {
    if (picked(el)) { const off = picked(el).querySelector("[data-automation-id=DELETE_charm]"); if (!off) return false; press(off); await until(() => !picked(el)); }
    press(el); el.focus(); put(el, v);
    for (const type of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true}));
    for (let n = 0, i; n < 75 && !picked(el); n++) { await wait(50); if (!picked(el) && (i = pickFound(prompts(), v, near)) && !i.on) { press(i.x); await until(() => picked(el)); } }
    const ok = !!picked(el); if (!ok) put(el, ""); el.blur(); return ok;
  }
  // A box that takes many, such as Workday's skills: each is searched for, and only taken if the list has that very one. "Python (Programming Language)" is Python.
  const pills = el => [...(el.closest("[data-automation-id=multiSelectContainer], [data-automation-id^=formField]")?.querySelectorAll("[data-automation-id=selectedItem]") || [])];
  const plain = t => same(t).replace(/\s*\([^)]*\)/g, "").replace(/[^\p{L}\p{N}+#]/gu, ""), alike = (a, b) => { const [x, y] = [plain(a), plain(b)], bare = t => t.replace(/js$/, "").replace(/(?<=\w{3})s$/, ""); return !!x && (x === y || bare(x).length > 2 && bare(x) === bare(y)); };
  // only: you changed the list by hand, so what isn't on it any more comes off.
  async function several(el, list, only) {
    const text = p => p.querySelector("[data-automation-label]")?.dataset.automationLabel || p.innerText, there = v => pills(el).some(p => alike(text(p), v));
    if (only) for (const p of pills(el)) if (!list.some(v => alike(text(p), v))) { const off = p.querySelector("[data-automation-id=DELETE_charm]"); if (off) { press(off); await until(() => !p.isConnected); } }
    // Workday ticks a search's only result by itself, and pressing a ticked one unticks it. So a lone result gets a moment first, and none is pressed while it's ticked.
    const search = async (v, words) => {
      let seenAt = 0; const eyes = new MutationObserver(() => { seenAt = Date.now(); }), before = new Set(prompts().map(o => o.x));
      press(el); el.focus({preventScroll: true}); put(el, words); eyes.observe(document.body, {childList: true, subtree: true});
      for (const type of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true}));
      for (let n = 0, lone = 0; n < 50 && !there(v); n++) {  // up to 2.5 seconds, or until the page has answered this search and gone still
        await wait(50); const all = prompts(), hit = all.find(o => plain(o.text) === plain(v)) || all.find(o => alike(o.text, v));
        if (hit && !hit.on && (!before.has(hit.x) || n > 15) && (all.length > 1 || ++lone > 12)) { press(hit.x); await until(() => there(v), 1000); break; }
        if (!hit && seenAt && Date.now() - seenAt > 600) break;
      }
      eyes.disconnect(); return there(v);
    };
    for (const v of list) {
      if (there(v)) continue;
      await pause(); const short = v.replace(/(?<=[A-Z]{2})s$/, ""); if (!await search(v, v) && short !== v) await search(v, short);  // APIs can be listed under API
    }
    // The list stays open over the page until something else is pressed.
    put(el, ""); el.blur(); const away = [...document.querySelectorAll("h1, h2, h3")].find(h => seen(h) && !h.closest("a, button")); if (away) press(away);
    return list.filter(v => !there(v));  // looked at last, so one that came off again counts as missing
  }
  const chosen = el => el.matches("input") ? !!el.value || [...(holder(el) !== el ? holder(el) : control(el)).querySelectorAll("[class*=single-value i], [class*=singleValue i], [class*=multi-value i], [class*=multiValue i]")].some(e => !/^(select|choose)\b/i.test(tidy(e.innerText))) : !/^([-–—\s]*$|[-–—\s]*(select|choose|please)\b)/i.test(tidy(el.innerText));

  const put = (el, value) => {  // the browser's own setter, because React keeps its own copy of the value
    const kind = el.matches("textarea") ? HTMLTextAreaElement : el.matches("select") ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(kind.prototype, "value").set.call(el, value);
    el.dispatchEvent(new InputEvent("input", {bubbles: true, composed: true, data: value, inputType: "insertText"})); el.dispatchEvent(new Event("change", {bubbles: true}));
  };
  const pickOne = (items, value) => items.find(o => same(o.text) === same(value));
  // From what a search turned up. Several places can share a name, so one is only taken if it's the sole match or in the state or country you saved.
  const pickFound = (items, value, near) => { const fit = items.filter(o => same(o.text).startsWith(same(value))); return pickOne(items, value) || (near ? fit.find(o => same(o.text).includes(same(near))) : fit.length === 1 && fit[0]); };

  // How many boxes there are to fill in, to tell when more have come since the page was read. Some draw their questions a while after their heading.
  let had = 0; const boxes = () => all("input:not([type=hidden]), textarea, select, [aria-haspopup=listbox]").filter(seen).length;
  let fields = [];  // {type, label, options, empty(), fill(value)}, kept here so answers can only go where they were asked for
  // Workday draws a box again once it has saved something. The new one has the same name, and takes the old one's place here.
  const live = f => f.el.isConnected || !f.el.matches("input, textarea") || f.type === "file" ? f.el : f.el = all(f.el.localName).find(x => x.type === f.el.type && seen(x) && label(x).slice(0, 600) === f.label) || f.el;
  async function scan() {
    await quiet(); fields = [];
    const add = (el, type, label, more) => { const f = {el, type, label: label.slice(0, 600), options: [], ...more}; if (label) fields.push(f); return f; };
    const done = new Set();
    for (const el of all("input, textarea, select, button, [role=radio], [role=combobox], [aria-haspopup=listbox]")) try {  // one odd control mustn't cost the rest of the form
      if (done.has(el) || el.disabled || el.readOnly && !el.matches("[role=combobox]") || el.closest("[aria-hidden=true], [role=search], header nav")) continue;
      const kind = el.matches("input") ? el.type : "";
      if (["hidden", "password", "submit", "button", "reset", "image", "search", "color", "range"].includes(kind)) continue;
      if (kind === "file" && /autofill|fill (out|in) (the |my |your )?application/i.test(fileLabel(el))) continue;  // the site's own reader, which would write over what's here
      if (kind === "file") { add(el, "file", fileLabel(el), {box: rim(el), empty() { return !(el.isConnected && el.files.length) && !(this.box !== el && this.box.isConnected && /[\w)]\.(pdf|docx?|rtf|txt|odt)\b/i.test(words(this.box))); }, fill: async file => {
          const bytes = Uint8Array.from(atob(file.data), c => c.charCodeAt(0)), box = new DataTransfer(); box.items.add(new File([bytes], file.name, {type: "application/pdf"}));
          el.files = box.files; el.dispatchEvent(new Event("input", {bubbles: true})); el.dispatchEvent(new Event("change", {bubbles: true})); return true; }}); continue; }
      if (kind === "radio" || kind === "checkbox" || el.matches("[role=radio]")) {
        const set = el.closest("fieldset, [role=radiogroup], [role=group]");
        const group = all(kind ? `input[type=${kind}]` : "[role=radio]").filter(x => x === el || !done.has(x) && (kind && el.name ? x.name === el.name && x.form === el.form : set && set.contains(x)));
        group.forEach(x => done.add(x));
        const labels = group.flatMap(x => [...(x.labels || [])]), box = [el, ...labels, up(el, 1)];
        if (!box.some(seen)) continue;
        if (group.length === 1 && kind === "checkbox" && /: i (currently|still) (work|study|attend)/i.test(label(el))) { add(el, "choice", label(el), {options: ["Yes"], empty: () => !el.checked, fill: async v => { if (el.checked !== !!v) el.click(); await wait(100); return el.checked === !!v; }}); continue; }
        if (group.length === 1) { if (kind === "checkbox") add(el, "tick", label(el), {empty: () => !el.checked, fill: async () => false}); continue; }
        const on = x => kind ? x.checked : x.getAttribute("aria-checked") === "true", texts = apart(group.map(own)), items = group.map((x, n) => ({x, text: texts[n]}));
        const title = set && set.querySelectorAll("input[type=radio], input[type=checkbox], [role=radio]").length === group.length && (words(set.querySelector("legend") || document.createElement("i")) || byId(set, set.getAttribute("aria-labelledby")).map(e => words(e)).join(" ") || tidy(set.getAttribute("aria-label") || ""));
        add(el, "choice", title || around(group, labels.length ? labels : group), {options: items.map(i => i.text), empty: () => !group.some(on), fill: async v => { const i = pickOne(items, v); if (!i) return false; for (const o of items) if (kind === "checkbox" && o !== i && on(o.x)) o.x.click(); if (!on(i.x)) i.x.click(); await wait(30); return on(i.x); }});
        continue;
      }
      if (el.matches("select")) {
        if (!seen(el)) continue;
        const items = () => [...el.options].filter(o => o.value !== "" && !o.disabled).map(o => ({value: o.value, text: o.text}));
        add(el, "choice", label(el), {options: items().map(o => tidy(o.text)), empty: () => el.value === "" || el.selectedIndex <= 0 && !/^\s*(yes|no)\s*$/i.test(el.selectedOptions[0]?.text || ""), fill: async v => { const i = pickOne(items(), v); if (!i) return false; put(el, i.value); return el.value === i.value; }});
        continue;
      }
      if (el.matches(PROMPT)) { if (seen(el) && /\bskills?\b/i.test(label(el))) add(el, "search", label(el), {many: true, empty: () => !pills(el).length, fill: async (v, only) => { const missed = await several(el, v.split(",").map(s => s.trim()).filter(Boolean), only); return {ok: pills(el).length > 0, missed}; }}); else if (seen(el)) add(el, "search", label(el), {empty: () => !picked(el), fill: (v, near) => prompt(el, v, near)}); continue; }
      if (el.matches("[role=combobox], [aria-haspopup=listbox], [aria-haspopup=listbox] input[aria-autocomplete=list]")) {
        if (el.matches("[aria-haspopup=listbox]:not([role=combobox])") && el.querySelector("[role=combobox], input:not([type=hidden])") || !seen(control(el))) continue;
        let options = [];
        const set = chosen(el) && el.matches("button") ? tidy(el.innerText) : "";  // Workday picks a country for you, and it's often the wrong one
        if (!chosen(el) || set) { options = (await open(el)).filter(o => o.matches("[role=option]")).map(said).filter(t => t && !/^([-–—\s]*|(select|choose)( one| an option)?[.…]*)$/i.test(t.replace(/^[-–—\s]+|[-–—\s]+$/g, ""))); close(el); }
        add(el, options.length ? "choice" : "search", label(el), {options, now: set, empty: () => !chosen(el), fill: async (v, near) => {
          let items = (await open(el)).map(x => ({x, text: said(x)})), i = pickOne(items, v);
          if (!i && el.matches("input")) { put(el, v); for (let n = 0; n < 60 && !i; n++) { await wait(50); items = listed(el).map(x => ({x, text: said(x)})); i = pickFound(items, v, near); } }
          if (!i) { if (el.matches("input")) put(el, ""); close(el); return false; }
          i.x.scrollIntoView({block: "nearest"}); press(i.x); const took = () => !el.isConnected || (set ? same(el.innerText) === same(v) : chosen(el)), ok = await until(took, 1000); el.blur(); return ok; }});
        continue;
      }
      if (el.matches("button")) {  // a Yes and a No button side by side
        const two = [...(el.parentElement?.querySelectorAll("button") || [])];
        if (tidy(el.innerText) !== "Yes" || two.length !== 2 || tidy(two[1].innerText) !== "No" || !seen(el)) continue;
        two.forEach(b => done.add(b)); el.parentElement.querySelectorAll("input").forEach(i => done.add(i));
        const on = b => b.getAttribute("aria-pressed") === "true" || /active|selected/i.test(b.className);
        let hit = false; two.forEach(b => b.addEventListener("click", () => { hit = true; }));  // some sites only show the choice by colour
        add(el, "choice", around(two), {options: ["Yes", "No"], empty: () => !hit && !two.some(on), fill: async v => { two[v === "Yes" ? 0 : 1].click(); await wait(30); return true; }});
        continue;
      }
      if (!seen(el)) continue;
      const f = add(el, ["number", "date"].includes(kind) ? kind : ["month", "week", "time", "datetime-local"].includes(kind) ? "tick" : "text", label(el), {max: el.maxLength > 0 ? el.maxLength : 0, long: el.matches("textarea"),
        empty: () => !live(f).value.trim(), fill: async v => { const el = live(f); el.focus({preventScroll: true}); put(el, v); el.blur(); return el.value === v || el.value.replace(/\D/g, "") === v.replace(/\D/g, "") && /\d/.test(v); }});
    } catch {}
    const main = form(), stray = f => main && f.type !== "file" && f.el.form && f.el.form !== main && fields.filter(x => x.el.form === f.el.form).length < 3 && fields.filter(x => x.el.form === main).length > 3;
    fields = fields.filter(f => !stray(f));  // a newsletter or a search box beside the application. A resume often has a form of its own
    had = boxes();
    return {url: location.href, title: document.title, fields: fields.map((f, id) => ({id, type: f.type, label: f.label, options: f.options, max: f.max || 0, long: !!f.long, many: !!f.many, now: f.now || "", auto: (f.el.autocomplete || "").split(" ").pop(), hint: hint(f.el), required: needed(f.el), on: !f.empty()})),
      step: step(), errors: wrong(), lists: ["Work Experience", "Education"].map(name => ({name, have: blocks(name), add: !!adder(name)})).filter(l => l.add),
      frames: [...document.querySelectorAll("iframe")].filter(f => seen(f) && f.offsetHeight > 250 && /^https:/.test(f.src) && new URL(f.src).origin !== location.origin).map(f => f.src)};
  }
  // Which questions have an answer now, wherever it was typed.
  const more = () => boxes() > had;
  const state = () => fields.map(f => { try { return (f.type === "file" || live(f).isConnected) && !f.empty(); } catch { return false; } });
  // Filling a box moves the keyboard to it, so it waits while you're typing on the page, and gives the keyboard back.
  let typed = 0; document.addEventListener("keydown", e => { if (e.isTrusted) typed = Date.now(); }, true);
  const pause = async () => { for (let n = 0; n < 50 && Date.now() - typed < 1500; n++) await wait(200); };
  async function fill(answers) {
    const out = [], back = document.activeElement;
    for (const {id, value, near, change} of answers) {
      await pause();
      const f = fields[id]; let ok = false;
      try { ok = !!f && live(f).isConnected && (change || f.empty()) && await f.fill(value, near); } catch {}
      out.push({id, ...(ok?.missed ? ok : {ok})});
    }
    if (back?.isConnected && back.matches("input, textarea") && document.hasFocus()) back.focus({preventScroll: true});
    return out;
  }
  // Brings a question into view and marks it for a moment. The panel keeps the keyboard, so typing there isn't interrupted.
  function show(id) {
    const el = fields[id]?.el; if (!el?.isConnected) return;
    const box = [el, control(el), ...(el.labels || []), up(el, 1), up(el, 2)].find(seen); if (!box) return;
    box.scrollIntoView({block: "center", behavior: "smooth"}); box.animate([{outline: "3px solid #ffc928", outlineOffset: "4px"}, {outline: "3px solid #ffc92800", outlineOffset: "4px"}], {duration: 2200, easing: "ease-in"});
  }
  // ---- Workday's steps ----
  const auto = name => all(`[data-automation-id="${name}"]`)[0], WORKDAY = /\.myworkday(jobs|site)\.com$/.test(location.hostname);
  const footer = () => ["pageFooterNextButton", "bottom-navigation-next-button"].map(auto).find(b => b && seen(b));
  const next = () => { const b = footer(); return b && /^(save and continue|continue|next)$/i.test(tidy(b.innerText)) ? b : null; };  // on the last step the same button sends the application
  // Other sites' account forms are told by their password boxes: two to make an account, one to sign in. A page can have both, so the bigger form counts.
  const secrets = () => { const boxes = all("input[type=password]").filter(seen), sets = [...new Set(boxes.map(b => b.form))].map(f => boxes.filter(b => b.form === f)); return sets.sort((a, b) => b.length - a.length)[0] || []; };
  const says = {create: /^(create( an?| my| your)?( new)?( candidate)? account|register|sign up)$/i, signIn: /^(sign ?in|log ?in)$/i};
  const presser = kind => auto(kind === "create" ? "createAccountSubmitButton" : "signInSubmitButton") || [secrets()[0]?.form, document].filter(Boolean).flatMap(r => all("button, input[type=submit], input[type=button], a[role=button], [role=button]", r)).find(b => seen(b) && !b.closest("header, nav") && says[kind].test(tidy(b.value || b.innerText || "")));
  const consent = () => auto("createAccountCheckbox") || (!WORKDAY && secrets().length > 1 ? all("input[type=checkbox]").filter(c => c.form === secrets()[0].form && /\b(agree|accept|consent|acknowledge)\b|terms of/i.test(part(c)) && !/news|notif|market|offers|text message|\bsms\b/i.test(part(c))).find((c, _, them) => them.length === 1) : null);
  const terms = () => consent() ? part(consent()) || "I agree to the terms" : "";
  // Everywhere else the buttons are told by their words, and only count inside the form the questions are in, so a newsletter's Submit doesn't.
  const form = () => { const forms = fields.map(f => f.el.isConnected && f.el.form).filter(Boolean); return forms.sort((a, b) => forms.filter(f => f === b).length - forms.filter(f => f === a).length)[0] || null; };
  const says_ = b => tidy(b.value && b.matches("input") ? b.value : b.innerText || b.getAttribute("aria-label") || "").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}?)]+$/gu, "");  // "Next →" is Next
  const pressable = () => fields.length ? all("button, input[type=submit], input[type=button], [role=button], a:not([href]), a[href^='#'], a[href^='javascript:']").filter(b => seen(b) && !b.closest("header, nav, footer:not(form footer), [role=dialog][aria-label*=cookie i]") && (!form() || form().contains(b) || b.form === form() || !b.form && b.type !== "submit")) : [];
  const SEND = /^(submit|send)( (my|your|this|the))?( job)?( application| resume| form)?( now)?$/i, ON = /^(next|continue|save (and|&) (continue|next|proceed)|next (step|page|section)|(proceed|continue|go) to (the )?next (step|page|section)|continue (my |your |to )?application|review( (my|your))?( application)?|proceed)$/i;
  const sender = () => { if (WORKDAY) { const b = footer(); return b && SEND.test(says_(b)) ? b : null; }
    const them = pressable(); return them.find(b => SEND.test(says_(b)) && /application/i.test(says_(b))) || them.find(b => SEND.test(says_(b))) || them.find(b => form() && b.type === "submit" && b.form === form() && /^apply( now)?$/i.test(says_(b))) || null; };
  const onward = () => pressable().find(b => ON.test(says_(b))) || null;
  // Whether the page says an application went through. The words have to thank you or say it was received, not just talk about applying.
  const thanks = () => /thank(s| you)[^.!]{0,30} for (applying|submitting|your (application|submission|interest))|application (has been |was |is )?(successfully )?(submitted|received|sent)\b|(received|submitted) your application|successfully applied/i.test((document.body?.innerText || "").slice(0, 6000).replace(/\s+/g, " "));
  // Where a sign-in page sends you to make an account instead, and Workday's page that asks which way to sign in first.
  const maker = () => auto("createAccountLink") || (WORKDAY ? null : all("a[href], button, [role=button]").find(b => seen(b) && !b.closest("header, nav, footer") && /^((new user\??|not registered\??) )?(create( an?| my| your)?( new)?( candidate)? account|register( now| here)?)$/i.test(says_(b))) || null);
  const byEmail = () => { const b = auto("SignInWithEmailButton"); return b && seen(b) ? b : null; };
  const step = () => !WORKDAY ? secrets().length > 1 || secrets()[0]?.autocomplete === "new-password" ? {kind: "create", terms: terms()} : secrets().length && !(sender() && !presser("signIn")) ? {kind: "signIn", create: !!maker()} : sender() ? {kind: "send"} : onward() ? {kind: "next"} : null
    : auto("createAccountSubmitButton") ? {kind: "create", terms: terms(), signIn: !!auto("signInLink")} : auto("signInSubmitButton") ? {kind: "signIn", create: !!maker()} : byEmail() ? {kind: "choose"} : next() ? {kind: "next"} : sender() ? {kind: "send"} : footer() ? {kind: "last"} : null;
  const group = name => all("[role=group]").find(g => byId(g, g.getAttribute("aria-labelledby")).some(e => same(e.innerText) === same(name)));
  const blocks = name => all("[role=group]").filter(g => byId(g, g.getAttribute("aria-labelledby")).some(e => new RegExp(`^${name} \\d+$`, "i").test(tidy(e.innerText)))).length;
  const adder = name => group(name) && [...group(name).querySelectorAll("button")].filter(b => /^add( another)?$/i.test(tidy(b.innerText))).pop();
  async function grow(lists) {
    for (const {name, want} of lists) for (let n = blocks(name); n < want && adder(name); n++) { press(adder(name)); for (let t = 0; t < 100 && blocks(name) <= n; t++) await wait(20); if (blocks(name) <= n) break; }
  }
  // The password only goes into the account form, on the site it was made for.
  async function account({host, password}) {
    if (host !== location.hostname || !["create", "signIn"].includes(step()?.kind)) return false;
    const boxes = secrets();
    for (const box of boxes) { box.focus({preventScroll: true}); put(box, password); box.blur(); }
    return boxes.length > 0 && boxes.every(b => b.value === password && (b.maxLength < 1 || password.length <= b.maxLength));
  }
  const wrong = () => [...new Set(all("[data-automation-id=errorMessage], [data-automation-id=errorBanner], [data-automation-id=inputAlert], [role=alert], [class*=error i]:not(input, select, textarea, body, form)").filter(seen).map(e => tidy(e.innerText)).filter(t => t && t.length < 250 && !/page is loaded/i.test(t)))].slice(0, 6);
  // A check that a person is here, waiting for one. The ones that work without a press don't count.
  const robot = () => all("iframe, #px-captcha, .cf-turnstile").some(e => seen(e) && (!e.matches("iframe") || /recaptcha\/(api2|enterprise)\/anchor(?!.*size=invisible)|hcaptcha\.com\/.*frame=checkbox(?!-invisible)|challenges\.cloudflare\.com|arkoselabs\.com|funcaptcha/i.test(e.src)));
  // agreed: the terms shown beside the button that was pressed. Anything else on the page isn't accepted.
  // alone: the agent presses, not you, so a check like that stays yours.
  async function go(kind, agreed = "", alone = false) {
    if (alone && robot()) return {moved: false, robot: true, errors: []};
    const was = step(), at = () => [location.href, step()?.kind, all("h2, [aria-current=step]").map(e => e.innerText).join()].join("|"), here = at();
    const button = kind === "toSignIn" ? auto("signInLink") : kind === "toCreate" ? maker() : kind === "choose" ? byEmail() : was?.kind !== kind ? null : kind === "next" ? (WORKDAY ? next() : onward()) : kind === "send" ? sender() : presser(kind);
    if (!button) return {moved: false, errors: ["Its button wasn't found. Press it on the page."]};
    if (button.disabled || button.getAttribute("aria-disabled") === "true") return {moved: false, errors: ["Its button is still off, so something on the page needs an answer first."]};
    const thanked = thanks(), old = wrong(), fresh = () => alone && kind === "send" ? wrong().filter(t => !old.includes(t)) : wrong();  // one that was there before says nothing about this press
    const tick = kind === "create" && consent();
    if (tick && !tick.checked && agreed === terms()) { tick.click(); await wait(50); }
    ([...button.parentElement.children].find(b => b.dataset.automationId === "click_filter") || button).click();  // only its own cover, never the one over another button
    const before = wrong().join();
    for (let n = 0; n < 150; n++) { await wait(100); if (at() !== here || kind === "send" && !thanked && thanks()) { await until(() => step() || thanks(), 6000); await quiet(300); return {moved: true, errors: []}; } if (n > 14 && fresh().length && (n > 50 || wrong().join() !== before)) break; }
    return {moved: false, errors: fresh()};
  }
  // Opens the application from its posting. An address is handed back for the panel to open, since a page can't open a new tab without a real press.
  // again: this page's Apply was pressed already, so only the choice that comes after it is. A button in a form with boxes would send it, so those are left alone.
  // alone: the agent presses. On a page with several jobs the first Apply could be another job's, so then none is pressed.
  async function apply(again, alone = false) {
    const asks = f => f && [...f.elements].some(e => e.matches("input:not([type=hidden], [type=submit], [type=button]), select, textarea"));
    const them = all("a[href], button, [role=button]").filter(b => seen(b) && !b.closest("[aria-hidden=true]") && !(!b.matches("a[href]") && asks(b.form || b.closest("form")))), named = says => them.find(b => says.test(says_(b)));
    const APPLY = /^(apply( now| here| online| today)?|apply (for|to)( this| the)? (job|role|position|opportunity|opening)( online| now)?|start( (my|your|an?))? application|i[’']?m interested)$/i, those = them.filter(b => APPLY.test(says_(b)));
    if (alone && !again && (new Set(those.filter(b => b.matches("a[href]") && !/^(#|javascript:)/i.test(b.getAttribute("href"))).map(b => b.href.split("#")[0])).size > 1 || those.filter(b => !b.matches("a[href]")).length > 2)) return {many: true};
    const b = auto("applyManually") || named(/^(apply manually|(apply|continue) (without an? account|as (a )?guest)|apply without (signing|logging) in)$/i) || !again && (auto("adventureButton") || those[0]);
    if (!b) return null;
    if (b.matches("a[href]") && /^https:/.test(b.href) && b.href.split("#")[0] !== location.href.split("#")[0]) return {url: b.href};
    b.click(); return {pressed: b.dataset.automationId || "apply"};
  }
  return {thanks, scan, state, more, fill, show, grow, account, go, apply};
})();
