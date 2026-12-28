// Runs in the page, and only after you choose "Fill this form". It lists the questions, and later puts in the answers you
// approved. It never presses a button that sends or continues, never ticks a box that agrees to something, and leaves alone
// whatever already has an answer.
globalThis.selvedge ??= (() => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), tidy = t => t.replace(/[*✱]/g, " ").replace(/\s+/g, " ").trim(), same = t => tidy(t).replace(/’/g, "'").toLowerCase();
  const all = (what, root = document) => [...root.querySelectorAll(what), ...[...root.querySelectorAll("*")].filter(e => e.shadowRoot).flatMap(e => all(what, e.shadowRoot))];
  // Only what a person can see. A page could hide extra fields to collect more than it shows.
  const seen = el => { const r = el.getBoundingClientRect(); return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) && r.width > 3 && r.height > 3 && r.right + scrollX > 0 && r.bottom + scrollY > 0; };
  const up = (el, n) => { for (; n && el.parentElement; n--) el = el.parentElement; return el; };
  const byId = (el, ids) => (ids || "").split(/\s+/).map(id => id && el.getRootNode().getElementById(id)).filter(Boolean);
  const CONTROLS = "input, select, textarea, button, script, style, [role=listbox], [role=option], [role=combobox]";
  // An element's own words, without those of the controls and anything in `not`.
  function words(el, not = []) {
    const out = [], walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) { const p = walk.currentNode.parentElement; if (p.checkVisibility({checkVisibilityCSS: true}) && !(p.closest(CONTROLS) && el.contains(p.closest(CONTROLS))) && !not.some(n => n.contains(p))) out.push(walk.currentNode.data); }
    return tidy(out.join(" "));
  }
  // Goes outwards from the control until there's some text, stopping where another question's control begins.
  function around(els, not = []) {
    for (let box = els[0].parentElement, n = 0; box && n < 7; box = box.parentElement, n++) {
      if (!els.every(e => box.contains(e))) continue;
      if ([...box.querySelectorAll("input:not([type=hidden]), select, textarea")].some(e => !els.includes(e) && !els.some(x => x.contains(e) || x.parentElement.contains(e)) && seen(e))) return "";
      const t = words(box, not); if (t) return t;
    }
    return "";
  }
  const label = el => byId(el, el.getAttribute("aria-labelledby")).map(e => words(e)).filter(Boolean).join(" ") || [...(el.labels || [])].map(l => words(l)).filter(Boolean).join(" ") || tidy(el.getAttribute("aria-label") || "")
    || around([el]) || tidy(el.placeholder || "") || el.name || "";
  // The button often only says "Attach", with what to attach further out.
  function fileLabel(el) {
    const what = /resume|résumé|\bcv\b|cover|transcript|portfolio/i;
    let t = label(el);
    for (let box = el.parentElement, n = 0; !what.test(t) && box && n < 7 && all("input[type=file]", box).length === 1; box = box.parentElement, n++) if (what.test(words(box))) t = words(box);
    return t.replace(/(?<=.)\b(attach|enter manually|accepted file types|drop your)\b.*$/i, "").trim().slice(0, 80);
  }
  const own = el => tidy([...(el.labels || [])].map(l => l.innerText).join(" ") || el.getAttribute("aria-label") || byId(el, el.getAttribute("aria-labelledby")).map(e => e.innerText).join(" ") || (el.matches("input") ? el.value : el.innerText));

  // ---- menus made from other elements, such as react-select ----
  const control = el => el.closest("[class*=control i]") || el;
  const press = el => { for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) el.dispatchEvent(new (type.startsWith("p") ? PointerEvent : MouseEvent)(type, {bubbles: true, cancelable: true, composed: true, button: 0})); };
  const listed = el => { const mine = byId(el, el.getAttribute("aria-controls") || el.getAttribute("aria-owns")).flatMap(l => l.matches("[role=option]") ? l : [...l.querySelectorAll("[role=option]")]);
    return mine.length ? mine : el.getAttribute("aria-expanded") === "true" ? [...document.querySelectorAll("[role=listbox] [role=option]")].filter(seen) : []; };
  async function open(el) {
    if (el.getAttribute("aria-expanded") !== "true") press(control(el));  // the whole click, since some open on the press and Greenhouse on the release
    for (let n = 0; n < 8 && !listed(el).length; n++) await wait(50);
    return listed(el);
  }
  const close = el => { if (el.getAttribute("aria-expanded") === "true") for (const type of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(type, {key: "Escape", code: "Escape", bubbles: true, cancelable: true})); el.blur(); };
  const chosen = el => el.matches("input") ? !!el.value || !!control(el).querySelector("[class*=single-value i], [class*=singleValue i], [class*=multi-value i], [class*=multiValue i]") : !/^(select|choose|please|$)/i.test(tidy(el.innerText));

  const put = (el, value) => {  // the browser's own setter, because React keeps its own copy of the value
    const kind = el.matches("textarea") ? HTMLTextAreaElement : el.matches("select") ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(kind.prototype, "value").set.call(el, value);
    el.dispatchEvent(new InputEvent("input", {bubbles: true, composed: true, data: value, inputType: "insertText"})); el.dispatchEvent(new Event("change", {bubbles: true}));
  };
  const pickOne = (items, value) => items.find(o => same(o.text) === same(value));
  // From what a search turned up. Several places can share a name, so one is only taken if it's the sole match or in the state or country you saved.
  const pickFound = (items, value, near) => { const fit = items.filter(o => same(o.text).startsWith(same(value))); return pickOne(items, value) || (near ? fit.find(o => same(o.text).includes(same(near))) : fit.length === 1 && fit[0]); };

  let fields = [];  // {type, label, options, empty(), fill(value)}, kept here so answers can only go where they were asked for
  async function scan() {
    fields = [];
    const add = (el, type, label, more) => label && fields.push({el, type, label: label.slice(0, 600), options: [], ...more});
    const done = new Set();
    for (const el of all("input, textarea, select, button, [role=radio], [role=combobox], [aria-haspopup=listbox]")) {
      if (done.has(el) || el.disabled || el.readOnly && !el.matches("[role=combobox]") || el.closest("[aria-hidden=true], [role=search], header nav")) continue;
      const kind = el.matches("input") ? el.type : "";
      if (["hidden", "password", "submit", "button", "reset", "image", "search", "color", "range"].includes(kind)) continue;
      if (kind === "file" && /autofill/i.test(fileLabel(el))) continue;  // the site's own reader, which would write over what's here
      if (kind === "file") { add(el, "file", fileLabel(el), {empty: () => !el.files.length, fill: async file => {
          const bytes = Uint8Array.from(atob(file.data), c => c.charCodeAt(0)), box = new DataTransfer(); box.items.add(new File([bytes], file.name, {type: "application/pdf"}));
          el.files = box.files; el.dispatchEvent(new Event("input", {bubbles: true})); el.dispatchEvent(new Event("change", {bubbles: true})); return true; }}); continue; }
      if (kind === "radio" || kind === "checkbox" || el.matches("[role=radio]")) {
        const set = el.closest("fieldset, [role=radiogroup], [role=group]");
        const group = all(kind ? `input[type=${kind}]` : "[role=radio]").filter(x => x === el || !done.has(x) && (kind && el.name ? x.name === el.name && x.form === el.form : set && set.contains(x)));
        group.forEach(x => done.add(x));
        const labels = group.flatMap(x => [...(x.labels || [])]), box = [el, ...labels, up(el, 1)];
        if (!box.some(seen)) continue;
        if (group.length === 1) { if (kind === "checkbox") add(el, "tick", label(el), {empty: () => !el.checked, fill: async () => false}); continue; }
        const on = x => kind ? x.checked : x.getAttribute("aria-checked") === "true", items = group.map(x => ({x, text: own(x)}));
        const title = set && set.querySelectorAll("input[type=radio], input[type=checkbox], [role=radio]").length === group.length && (words(set.querySelector("legend") || document.createElement("i")) || byId(set, set.getAttribute("aria-labelledby")).map(e => words(e)).join(" ") || tidy(set.getAttribute("aria-label") || ""));
        add(el, "choice", title || around(group, labels.length ? labels : group), {options: items.map(i => i.text), empty: () => !group.some(on), fill: async v => { const i = pickOne(items, v); if (!i) return false; i.x.click(); await wait(30); return on(i.x); }});
        continue;
      }
      if (el.matches("select")) {
        if (!seen(el)) continue;
        const items = () => [...el.options].filter(o => o.value !== "" && !o.disabled).map(o => ({value: o.value, text: o.text}));
        add(el, "choice", label(el), {options: items().map(o => tidy(o.text)), empty: () => el.value === "" || el.selectedIndex <= 0 && !/^\s*(yes|no)\s*$/i.test(el.selectedOptions[0]?.text || ""), fill: async v => { const i = pickOne(items(), v); if (!i) return false; put(el, i.value); return el.value === i.value; }});
        continue;
      }
      if (el.matches("[role=combobox], [aria-haspopup=listbox]")) {
        if (el.matches("[aria-haspopup=listbox]:not([role=combobox])") && el.querySelector("[role=combobox]") || !seen(control(el))) continue;
        let options = [];
        if (!chosen(el)) { options = (await open(el)).map(o => tidy(o.innerText)).filter(Boolean); close(el); }
        add(el, options.length ? "choice" : "search", label(el), {options, empty: () => !chosen(el), fill: async (v, near) => {
          let items = (await open(el)).map(x => ({x, text: x.innerText})), i = pickOne(items, v);
          if (!i && el.matches("input")) { put(el, v); for (let n = 0; n < 25 && !i; n++) { await wait(120); items = listed(el).map(x => ({x, text: x.innerText})); i = pickFound(items, v, near); } }
          if (!i) { if (el.matches("input")) put(el, ""); close(el); return false; }
          i.x.scrollIntoView({block: "nearest"}); press(i.x); await wait(80); const ok = chosen(el); el.blur(); return ok; }});
        continue;
      }
      if (el.matches("button")) {  // a Yes and a No button side by side
        const two = [...el.parentElement.querySelectorAll("button")];
        if (tidy(el.innerText) !== "Yes" || two.length !== 2 || tidy(two[1].innerText) !== "No" || !seen(el)) continue;
        two.forEach(b => done.add(b)); el.parentElement.querySelectorAll("input").forEach(i => done.add(i));
        const on = b => b.getAttribute("aria-pressed") === "true" || /active|selected/i.test(b.className);
        add(el, "choice", around(two), {options: ["Yes", "No"], empty: () => !two.some(on), fill: async v => { two[v === "Yes" ? 0 : 1].click(); await wait(30); return true; }});
        continue;
      }
      if (!seen(el)) continue;
      add(el, ["number", "date"].includes(kind) ? kind : ["month", "week", "time", "datetime-local"].includes(kind) ? "tick" : "text", label(el), {max: el.maxLength > 0 ? el.maxLength : 0, long: el.matches("textarea"),
        empty: () => !el.value.trim(), fill: async v => { el.focus({preventScroll: true}); put(el, v); el.blur(); return el.value === v || el.value.replace(/\D/g, "") === v.replace(/\D/g, "") && /\d/.test(v); }});
    }
    return {url: location.href, title: document.title, fields: fields.map((f, id) => ({id, type: f.type, label: f.label, options: f.options, max: f.max || 0, long: !!f.long, auto: (f.el.autocomplete || "").split(" ").pop()})).filter(f => fields[f.id].empty()),
      frames: [...document.querySelectorAll("iframe")].filter(f => seen(f) && f.offsetHeight > 250 && /^https:/.test(f.src) && new URL(f.src).origin !== location.origin).map(f => f.src)};
  }
  async function fill(answers) {
    const out = [];
    for (const {id, value, near} of answers) {
      const f = fields[id]; let ok = false;
      try { ok = !!f && f.el.isConnected && f.empty() && await f.fill(value, near); } catch {}
      out.push({id, ok});
    }
    return out;
  }
  return {scan, fill};
})();
