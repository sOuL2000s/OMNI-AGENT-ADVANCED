"use strict";
/* Omni web interface. No build step, no dependencies (Temml, for maths, is optional).
   Sections: helpers, icons, markdown, chat stream, work trace, composer, voice,
   stage (previews), settings panels, start-up. */

/* ---------- helpers ---------- */
const $ = s => document.querySelector(s);
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k in el && k !== "list" && k !== "form" && k !== "style") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false)
    el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}
const ICONS = {
  menu: "M4 6h16M4 12h16M4 18h10", side: "M4 5h16v14H4zM9.5 5v14", plus: "M12 5v14M5 12h14", x: "M6 6l12 12M18 6 6 18", up: "M12 19V5M6 11l6-6 6 6", down: "M12 5v14M6 13l6 6 6-6",
  drop: "m7 10 5 5 5-5", chev: "m9 6 6 6-6 6", tick: "m5 12.5 4.5 4.5L19 7.5", folder: "M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  file: "M7 3h7l5 5v11a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM14 3v5h5", clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7.5V12l3 2", gear: "M4 7h10M18 7h2M4 17h2M10 17h10M16 4.8v4.4M8 14.8v4.4",
  pen: "M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19zM14.5 6.5l3 3", bin: "M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7", copy: "M9 9h10v11H9zM5 15V4h10", redo: "M4 12a8 8 0 1 0 2.6-5.9L4 8.5M4 4v4.5h4.5",
  speak: "M5 9.5v5h3.5L13 18.5v-13L8.5 9.5zM16.5 9a4.5 4.5 0 0 1 0 6M19 6.5a8 8 0 0 1 0 11", mic: "M12 3.5a2.8 2.8 0 0 0-2.8 2.8v5a2.8 2.8 0 0 0 5.6 0v-5A2.8 2.8 0 0 0 12 3.5zM6 11a6 6 0 0 0 12 0M12 17v3.5",
  clip: "m19 11.5-7.3 7.2a4.6 4.6 0 0 1-6.5-6.5L12.7 5a3 3 0 0 1 4.3 4.3l-7.4 7.3a1.5 1.5 0 0 1-2.1-2.1L14 8", stop: "M8 8h8v8H8z",
  term: "M4 5h16v14H4zM7.5 9.5 10 12l-2.5 2.5M12.5 15H16", globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3.5 12h17M12 3c5 5 5 13 0 18-5-5-5-13 0-18z", search: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM20 20l-4.8-4.8",
  eye: "M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 14.8a2.8 2.8 0 1 0 0-5.6 2.8 2.8 0 0 0 0 5.6z", screen: "M3.5 5h17v11h-17zM9 20h6M12 16v4", brain: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.6 10.8c.6.5 1 1.2 1 2V16h5.200v-.2c0-.8.400-1.500 1-2A6 6 0 0 0 12 3z",
  list: "M9 6h11M9 12h11M9 18h11M4.500 6h.1M4.500 12h.1M4.500 18h.1", team: "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3.500 19c0-3 2.500-5 5.500-5s5.500 2 5.500 5M16 5.500a3 3 0 0 1 0 5.400M17.500 14.300c1.900.700 3 2.400 3 4.700",
  plug: "M9 3v5M15 3v5M6.500 8h11v3.500a5.500 5.500 0 0 1-11 0zM12 17v4", hand: "M8 12V6.500a1.500 1.500 0 0 1 3 0V11V5a1.500 1.500 0 0 1 3 0v6V6.500a1.500 1.500 0 0 1 3 0V14a6 6 0 0 1-6 6.500c-3 0-4.300-1.500-5.500-3.700L4 13.500a1.500 1.500 0 0 1 2.600-1.400z", bolt: "M13 3 5 13.500h6L10 21l8-10.500h-6z",
  book: "M5 4.500h11a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11", gauge: "M4.500 17a8.500 8.500 0 1 1 15 0M12 14l4-5", play: "M7 5l11 7-11 7z", ext: "M14 5h5v5M19 5l-8 8M17 14v5H5V7h5", dl: "M12 4v11M7 11l5 5 5-5M5 20h14", pin: "M12 21s6.500-6 6.500-11a6.500 6.500 0 1 0-13 0C5.500 15 12 21 12 21z",
  chat: "M4 5h16v11H10l-4 4v-4H4z", chart: "M5 20V10M12 20V4M19 20v-7", undo: "M8 5 4 9l4 4M4 9h10a6 6 0 0 1 0 12h-3" };
function ico(n) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "i i-" + n); s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path"); p.setAttribute("d", ICONS[n] || ICONS.file); s.append(p); return s;
}
const ib = (icon, label, fn, cls = "ib") => h("button", { class: cls, title: label, "aria-label": label, onclick: fn }, ico(icon));
function toast(t, ms = 3200) { const e = h("div", { class: "toast", text: t }); $("#toasts").append(e); setTimeout(() => e.remove(), ms); }
async function api(path, body, opt = {}) {
  const init = body === undefined && !opt.post ? { headers: { "X-Omni": "1" } }
    : { method: "POST", headers: { "X-Omni": "1", "Content-Type": "application/json" }, body: JSON.stringify(body || {}) };
  const r = await fetch(path, init);
  if (r.status === 401) throw new Error("not authorised: open the link printed in the terminal again");
  let d = {}; try { d = await r.json(); } catch (_) {}
  if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
  return d;
}
const store = { get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} } };
const rid = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, "0")).join("");
async function copyText(t, btn) {
  try { await navigator.clipboard.writeText(t); }
  catch (_) { const a = h("textarea", { value: t }); document.body.append(a); a.select(); const ok = document.execCommand("copy"); a.remove(); if (!ok) return toast("Copying was blocked. Select the text and press Ctrl+C."); }
  if (btn && btn.querySelector("svg")) { const old = btn.firstChild; btn.replaceChild(ico("tick"), old); setTimeout(() => btn.firstChild && btn.replaceChild(old, btn.firstChild), 1300); } else toast("Copied");
}
const base = p => String(p || "").split(/[\\/]/).filter(Boolean).pop() || String(p || "");
const kb = n => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
const timeAgo = s => s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " d ago";
const clock = s => s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
function withFocus(fn) {
  const el = document.activeElement, key = el && el.dataset && el.dataset.persist, a = el && el.selectionStart;
  const out = fn();
  if (key) requestAnimationFrame(() => { const t = document.querySelector(`[data-persist="${CSS.escape(key)}"]`); if (t && t !== document.activeElement) { t.focus({ preventScroll: true }); try { t.setSelectionRange(a, a); } catch (_) {} } });
  return out;
}
function entrable(input, action) { input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); action(); } }); return input; }

/* dialogs */
let dlgDone = null;
function dialog(title, msg, yes, initial) {
  if (dlgDone) return Promise.resolve(null);
  const back = document.activeElement, inp = $("#dlgIn");
  $("#dlgTitle").textContent = title; $("#dlgMsg").textContent = msg || ""; $("#dlgMsg").hidden = !msg; $("#dlgYes").textContent = yes || "OK";
  inp.hidden = initial === undefined; inp.value = initial || ""; $("#modalbg").classList.add("on");
  (initial === undefined ? $("#dlgYes") : inp).focus(); inp.select();
  return new Promise(res => { dlgDone = ok => { $("#modalbg").classList.remove("on"); dlgDone = null; if (back && back.focus) back.focus({ preventScroll: true }); res(ok ? (initial === undefined ? true : inp.value) : (initial === undefined ? false : null)); }; });
}
const confirmDlg = (t, m, y) => dialog(t, m, y);
const promptDlg = (t, m, v = "") => dialog(t, m, "Save", v);

/* ---------- markdown ---------- */
const KW = new Set(("abstract and as async await break case catch class const continue def default del do elif else enum except export extends final finally fn for from func function global go if impl implements import in instanceof interface is lambda let match mod mut namespace new not or package pass private protected pub public raise return select self static struct super switch then this throw throws trait try type typeof union unsafe use using var virtual void where while with yield " +
  "None True False null true false undefined nil int float double char string bool boolean str echo fi done esac local").split(" "));
const SQLKW = /^(select|from|where|insert|into|values|update|set|delete|create|table|drop|alter|join|left|right|inner|outer|on|group|by|order|having|limit|as|and|or|not|null|primary|key|distinct|union|all|exists|in|like|between|case|when|then|else|end)$/i;
function highlight(src, lang) {
  const frag = document.createDocumentFragment(), L = (lang || "").toLowerCase();
  if (src.length > 60000 || /^(text|txt|plain|output|log)$/.test(L)) { frag.append(src); return frag; }
  const hash = /^(py|python|sh|bash|shell|zsh|rb|ruby|yaml|yml|toml|ini|r|perl|dockerfile|makefile|powershell|ps1|)$/.test(L), dash = /sql|lua|haskell/.test(L), mark = /html|xml|svg|vue/.test(L);
  const com = mark ? "<!--[\\s\\S]*?(?:-->|$)" : "\\/\\*[\\s\\S]*?(?:\\*\\/|$)" + (hash ? "|(?<![\\w$&{\\\\])#[^\\n]*" : "|(?<!:)\\/\\/[^\\n]*") + (dash ? "|--[^\\n]*" : "");
  const re = new RegExp(`(${com})|("""[\\s\\S]*?(?:"""|$)|'''[\\s\\S]*?(?:'''|$)|"(?:\\\\.|[^"\\\\\\n])*"|'(?:\\\\.|[^'\\\\\\n])*'|\`(?:\\\\.|[^\`\\\\])*\`)|(\\b(?:0x[\\da-f]+|\\d+(?:\\.\\d+)?(?:e[+-]?\\d+)?)\\b)|([A-Za-z_$][\\w$]*)(?=(\\s*\\()?)`, "gi");
  let last = 0, m;
  while ((m = re.exec(src))) {
    if (!m[0]) { re.lastIndex++; continue; }
    const c = m[1] ? "c" : m[2] ? "s" : m[3] ? "n" : (KW.has(m[4]) || (/sql/.test(L) && SQLKW.test(m[4]))) ? "k" : m[5] ? "f" : "";
    if (!c) continue;
    if (m.index > last) frag.append(src.slice(last, m.index));
    frag.append(h("span", { class: c, text: m[0] })); last = m.index + m[0].length;
  }
  frag.append(src.slice(last)); return frag;
}
function maths(tex, display) {
  const el = h(display ? "div" : "span", { class: display ? "math" : "" });
  try { if (!window.temml) throw 0; temml.render(tex, el, { displayMode: !!display, throwOnError: true }); } catch (_) { el.replaceChildren(h("code", { text: tex })); }
  return el;
}
const FILEISH = /^(?:[A-Za-z]:\\|\.{0,2}\/)?[\w .@()\-\\/]*[\w)\-]\.(html?|svg|png|jpe?g|gif|webp|pdf|md|txt|csv|json|py|js|ts|tsx|jsx|css|sh|yml|yaml|toml|sql|java|c|cpp|h|go|rs|docx|xlsx|pptx|tex|ipynb|log)$/i;
function inline(text) {
  const frag = document.createDocumentFragment();
  const re = /(`+)(.+?)\1|\\\((.+?)\\\)|\$\$(.+?)\$\$|(?<![\w$\\])\$(?!\s)([^$\n]+?)(?<!\s)\$(?![\w$])|\*\*(.+?)\*\*(?!\*)|(?<!\w)__(.+?)__(?!\w)|~~(.+?)~~|(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])|(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)|(\[local file: [^\]]+\])|!\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)|\[([^\]]+)\]\(<?((?:https?:\/\/|mailto:)[^)\s>]+|[^)\s>:]+)>?(?:\s+"[^"]*")?\)|(https?:\/\/[^\s<>"`]+[^\s<>"`.,;:!?)\]'*])|\\([\\`*_{}[\]()#+\-.!$|~>])|<br\s*\/?>/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) frag.append(text.slice(last, m.index));
    last = m.index + m[0].length;
    if (m[2] !== undefined) { const t = m[2].trim(); frag.append(h("code", FILEISH.test(t) ? { class: "file", text: t, tabindex: "0", title: "Open", onclick: () => openFile(t), onkeydown: e => e.key === "Enter" && openFile(t) } : { text: t })); }
    else if (m[3] !== undefined) frag.append(maths(m[3])); else if (m[4] !== undefined) frag.append(maths(m[4], true));
    else if (m[5] !== undefined) { if (/^[\d.,\s]+$|^\d[\d.,]*\s.*\d$/.test(m[5]) && !/[\\^_=]/.test(m[5])) frag.append(m[0]); else frag.append(maths(m[5])); }
    else if (m[6] !== undefined || m[7] !== undefined) frag.append(h("strong", {}, inline(m[6] ?? m[7])));
    else if (m[8] !== undefined) frag.append(h("s", {}, inline(m[8])));
    else if (m[9] !== undefined || m[10] !== undefined) frag.append(h("em", {}, inline(m[9] ?? m[10])));
    else if (m[11] !== undefined) frag.append(h("code", { text: base(m[11].slice(13, -1)), title: m[11] }));
    else if (m[13] !== undefined || (m[15] && /^(https?|mailto):/.test(m[15]))) frag.append(h("a", { href: m[13] || m[15], target: "_blank", rel: "noopener noreferrer" }, m[13] ? (m[12] || "image") : inline(m[14])));
    else if (m[15] !== undefined) { const t = decodeURIComponent(m[15].replace(/%(?![\da-f]{2})/gi, "%25")); frag.append(h("a", { href: "#", onclick: e => { e.preventDefault(); openFile(t); } }, m[14])); }
    else if (m[16] !== undefined) frag.append(h("a", { href: m[16], target: "_blank", rel: "noopener noreferrer", text: m[16].length > 70 ? m[16].slice(0, 67) + "…" : m[16] }));
    else if (m[17] !== undefined) frag.append(m[17]); else frag.append(h("br"));
  }
  if (last < text.length) frag.append(text.slice(last));
  return frag;
}
function codeBlock(body, lang, open) {
  const code = h("code", {}, highlight(body, lang)), l = (lang || "").toLowerCase();
  const kind = /^(html?|svg|mermaid)$/.test(l) ? l.replace("htm", "html").replace("htmll", "html") : (/^\s*<(!doctype html|html)/i.test(body) ? "html" : /^\s*<svg[\s>]/i.test(body) ? "svg" : "");
  const cp = h("button", { class: "ghost", onclick: () => { copyText(body, cp); } }, ico("copy"), "Copy");
  return h("div", { class: "codeb" }, h("div", { class: "hd" }, h("span", { text: lang || "text" }),
    kind && !open ? h("button", { class: "ghost", onclick: () => previewContent(body, kind) }, ico("eye"), "Preview") : null, cp), h("pre", {}, code));
}
function md(src) {
  const root = h("div"), L = String(src).replace(/\r\n?/g, "\n").split("\n"); let i = 0;
  const FENCE = /^(\s*)(`{3,}|~{3,})\s*([\w+#.\-]*)[^\n`]*$/, ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/, ROW = /^\s*\|?.*\|.*$/, SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  const cells = l => l.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, "|"));
  const starts = l => FENCE.test(l) || ITEM.test(l) || /^#{1,6}\s/.test(l) || /^\s*>/.test(l) || /^\s*([-*_])(\s*\1){2,}\s*$/.test(l) || /^\s*(\$\$|\\\[)/.test(l);
  function block(into, stop) {
    while (i < L.length && !(stop && stop(L[i]))) {
      const ln = L[i]; let m;
      if (!ln.trim()) { i++; continue; }
      if ((m = FENCE.exec(ln))) {
        const buf = [], pad = m[1].length, close = new RegExp("^\\s*" + m[2][0] + "{" + m[2].length + ",}\\s*$"); i++;
        while (i < L.length && !close.test(L[i])) buf.push(L[i++].replace(new RegExp("^\\s{0," + pad + "}"), ""));
        const open = i >= L.length; i++; into.append(codeBlock(buf.join("\n"), m[3], open)); continue;
      }
      if ((m = /^\s*(\$\$|\\\[)(.*)$/.exec(ln))) {
        const end = m[1] === "$$" ? "$$" : "\\]"; let t = m[2], k = t.indexOf(end); i++;
        while (k < 0 && i < L.length) { t += "\n" + L[i++]; k = t.indexOf(end); }
        into.append(maths(k < 0 ? t : t.slice(0, k), true)); const rest = k < 0 ? "" : t.slice(k + 2).trim(); if (rest) into.append(h("p", {}, inline(rest))); continue;
      }
      if ((m = /^(#{1,6})\s+(.*?)\s*#*$/.exec(ln))) { into.append(h("h" + Math.min(4, m[1].length), {}, inline(m[2]))); i++; continue; }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(ln)) { into.append(h("hr")); i++; continue; }
      if (ROW.test(ln) && ln.includes("|") && i + 1 < L.length && SEP.test(L[i + 1]) && L[i + 1].includes("-") && cells(ln).length === cells(L[i + 1]).length && cells(ln).length > 1) {
        const hd = cells(ln), al = cells(L[i + 1]).map(c => c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : "left"); i += 2; const tb = h("tbody");
        const pad = ci => "text-align:" + al[ci] + (al[ci] === "right" ? ";font-variant-numeric:tabular-nums" : "");
        while (i < L.length && L[i].trim() && L[i].includes("|")) { const c = cells(L[i++]); tb.append(h("tr", {}, ...hd.map((_, ci) => h("td", { style: pad(ci) }, inline(c[ci] || ""))))); }
        into.append(h("div", { class: "tbl" }, h("table", {}, h("thead", {}, h("tr", {}, ...hd.map((c, ci) => h("th", { style: pad(ci) }, inline(c))))), tb))); continue;
      }
      if (/^\s*>/.test(ln)) { const buf = []; while (i < L.length && /^\s*>/.test(L[i])) buf.push(L[i++].replace(/^\s*>\s?/, "")); const q = md(buf.join("\n")); into.append(h("blockquote", {}, ...q.childNodes)); continue; }
      if ((m = ITEM.exec(ln))) {
        const ind = m[1].length, ord = /\d/.test(m[2]), list = h(ord ? "ol" : "ul", ord && parseInt(m[2]) !== 1 ? { start: parseInt(m[2]) } : {}); into.append(list);
        while (i < L.length && (m = ITEM.exec(L[i])) && m[1].length >= ind && m[1].length < ind + 2 && /\d/.test(m[2]) === ord) {
          const li = h("li"), task = /^\[([ xX])\]\s+(.*)$/.exec(m[3]), w = ind + m[2].length + 1; list.append(li); i++;
          if (task) { li.className = "task"; li.append(h("input", { type: "checkbox", disabled: true, checked: task[1] !== " " }), inline(task[2])); } else li.append(inline(m[3]));
          while (i < L.length) {
            const n = L[i]; if (!n.trim()) { const nx = L[i + 1] || ""; if (nx.trim() && (/^\s*/.exec(nx)[0].length >= Math.min(w, ind + 2))) { i++; continue; } if (ITEM.test(nx) && /^\s*/.exec(nx)[0].length === ind) i++; break; }
            const d = /^\s*/.exec(n)[0].length; if (d < ind + 2 && (starts(n) || L[i - 1].trim() === "")) break;
            if (d < ind + 2) { li.append(" ", inline(n.trim())); i++; continue; }
            if (starts(n)) { block(li, x => x.trim() && /^\s*/.exec(x)[0].length < ind + 2); continue; }
            li.append(h("br"), inline(n.trim())); i++;
          }
        }
        continue;
      }
      const p = h("p"); into.append(p); let first = true;
      while (i < L.length && L[i].trim() && (first || !(starts(L[i]) || (stop && stop(L[i]))))) { if (!first) p.append(h("br")); p.append(inline(L[i].trim())); first = false; i++; }
    }
  }
  block(root); return root;
}

/* ---------- state ---------- */
let sid = store.get("omni_sid") || rid(), cursor = 0, busy = false, polling = 0, S = null, modelCache = {}, mode = "ask", effort = "balanced", chatTitle = "";
store.set("omni_sid", sid);
const msgs = $("#msgs"), logEl = $("#log"), mainEl = $("main");
let stick = true;
logEl.addEventListener("scroll", () => { stick = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 90; $("#scrollDown").classList.toggle("on", !stick); }, { passive: true });
function toBottom(force) { if (force) stick = true; if (stick) logEl.scrollTop = logEl.scrollHeight; $("#scrollDown").classList.toggle("on", !stick); }
{ const ro = new ResizeObserver(() => toBottom()); ro.observe(msgs); ro.observe(logEl); }
function setTitle(t) { chatTitle = t || ""; $("#title").textContent = t && t !== "New chat" ? t : ""; document.title = t && t !== "New chat" ? t + " - Omni" : "Omni"; }

/* ---------- work trace: say what each step did, in words ---------- */
const V = { // tool: [icon, done, doing, which argument names the target, plain words?]
  read_file: ["file", "Read", "Reading", "path"], write_file: ["pen", "Wrote", "Writing", "path"], edit_file: ["pen", "Edited", "Editing", "path"], multi_edit: ["pen", "Edited", "Editing", "path"],
  list_dir: ["folder", "Looked in", "Looking in", "path"], glob_files: ["search", "Found files matching", "Finding files matching", "pattern"], search_files: ["search", "Searched files for", "Searching files for", "pattern"],
  run_shell: ["term", "Ran", "Running", "command"], execute_python: ["term", "Ran Python", "Running Python", "code"], wait_background: ["term", "Waited for a background job", "Waiting for a background job", ""], tail_background: ["term", "Checked a background job", "Checking a background job", ""], stop_background: ["term", "Stopped a background job", "Stopping a background job", ""],
  web_search: ["search", "Searched the web for", "Searching the web for", "query", 1], web_fetch: ["globe", "Read", "Reading", "url"], view_image: ["eye", "Looked at", "Looking at", "path"], read_pdf: ["book", "Read", "Reading", "path"],
  delegate_task: ["team", "Used helpers for", "Helpers working on", "goal", 1], parallel_tasks: ["bolt", "Ran several steps at once", "Running several steps at once", ""], memory_save: ["brain", "Remembered", "Saving to memory", "text", 1], memory_store_fact: ["brain", "Remembered", "Saving to memory", "value", 1], memory_search: ["brain", "Searched memory for", "Searching memory for", "query", 1], session_search: ["chat", "Searched past chats for", "Searching past chats for", "query", 1],
  skill_read: ["book", "Used the skill", "Reading the skill", "name", 1], skill_save: ["book", "Saved the skill", "Saving the skill", "name", 1], schedule_task: ["clock", "Scheduled", "Scheduling", "name", 1], ask_user: ["chat", "Asked you", "Asking you", "question", 1], tool_search: ["plug", "Looked for tools for", "Looking for tools for", "query", 1] };
const BR = { open: ["Opened", "Opening", "url"], click: ["Clicked in the browser", "Clicking in the browser"], type: ["Typed", "Typing", "text"], select: ["Chose", "Choosing", "text"], press: ["Pressed", "Pressing", "key"], screenshot: ["Took a browser screenshot", "Taking a browser screenshot"], find: ["Looked on the page for", "Looking on the page for", "text"], scroll: ["Scrolled the page", "Scrolling the page"], back: ["Went back a page", "Going back"], snapshot: ["Read the page", "Reading the page"], close: ["Closed the tab", "Closing the tab"] };
const PC = { screenshot: ["Looked at the screen", "Looking at the screen"], zoom: ["Looked closer at the screen", "Looking closer"], click: ["Clicked on the desktop", "Clicking on the desktop"], double_click: ["Double-clicked", "Double-clicking"], right_click: ["Right-clicked", "Right-clicking"], type: ["Typed", "Typing", "text"], key: ["Pressed", "Pressing", "keys"], scroll: ["Scrolled", "Scrolling"], wait: ["Waited", "Waiting"], move: ["Moved the mouse", "Moving the mouse"], drag: ["Dragged", "Dragging"] };
function describe(name, a) {
  let v = V[name], icon, done, doing, arg, words;
  if (name === "browser" || name === "computer") { const x = (name === "browser" ? BR : PC)[a.action] || ["Used the " + name, "Using the " + name]; icon = name === "browser" ? "globe" : "screen"; [done, doing, arg] = x; words = arg !== "url"; }
  else if (v) [icon, done, doing, arg, words] = v;
  else { const m = /^mcp__(.+?)__(.+)$/.exec(name || ""); icon = m ? "plug" : /^(docx|xlsx|pptx)/.test(name) ? "file" : /^admin/.test(name) ? "gear" : "bolt"; const nice = (m ? m[2] : name || "tool").replace(/_/g, " "); done = m ? m[1] + ": " + nice : nice[0].toUpperCase() + nice.slice(1); doing = done; arg = a.path ? "path" : a.query ? "query" : ""; }
  let t = arg && a[arg] !== undefined ? String(a[arg]) : "";
  if (arg === "path") t = t === "." || !t ? "the workspace" : base(t); if (arg === "url") t = t.replace(/^https?:\/\/(www\.)?/, ""); if (arg === "code") t = "";
  return { icon, done, doing, target: t.replace(/\s+/g, " ").slice(0, 200), words: words || t === "the workspace" };
}
let trace = null, planEl = null, thinkEl = null; const steps = {};
function traceBox() {
  if (trace) return trace;
  const sum = h("summary", {}, h("span", { class: "lit" }), h("span", { class: "lbl", text: "Working" }), ico("chev"));
  const el = h("details", { class: "trace", open: true }, sum, h("div", { class: "steps" }));
  trace = { el, body: el.lastChild, lbl: sum.querySelector(".lbl"), n: 0, t0: Date.now(), bad: 0, touched: false };
  sum.addEventListener("click", () => { trace && (trace.touched = true); });
  add(el); return trace;
}
function closeTrace(live) {
  if (thinkEl) thinkEl = null;
  if (!trace) return; const t = trace; trace = null; t.el.querySelector(".lit")?.remove();
  const s = Math.round((Date.now() - t.t0) / 1000);
  t.lbl.textContent = (t.n ? `${t.n} step${t.n > 1 ? "s" : ""}` : "Thought it through") + (live && s > 1 ? ` in ${clock(s)}` : "") + (t.bad ? `, ${t.bad} hit a problem` : "");
  if (!t.touched) t.el.open = false;
}
function argBody(name, a, raw) {
  if (name === "write_file") return [codeBlock(String(a.content || ""), String(a.path || "").split(".").pop(), true)];
  if (name === "edit_file" || name === "multi_edit") { const es = a.edits || [a]; return [h("pre", { style: "padding:0" }, h("div", { class: "diff" }, ...(Array.isArray(es) ? es : []).flatMap(e => [...String(e.old ?? e.old_string ?? "").split("\n").map(l => h("div", { class: "d", text: "- " + l })), ...String(e.new ?? e.new_string ?? "").split("\n").map(l => h("div", { class: "a", text: "+ " + l }))])))]; }
  if (name === "run_shell") return [h("pre", { text: "$ " + (a.command || "") })];
  if (name === "execute_python") return [codeBlock(String(a.code || ""), "python", true)];
  if (name === "web_search" || name === "web_fetch" || name === "read_file" || name === "list_dir") return [];
  return raw && raw !== "{}" ? [h("pre", { text: raw })] : [];
}
function toolStart(ev, live) {
  let a = {}, raw = ev.text || ""; try { a = JSON.parse(raw) || {}; raw = JSON.stringify(a, null, 2); } catch (_) {}
  if (ev.name === "todo") { if (ev.id) steps[ev.id] = { todo: true }; if (a.todos) drawPlan(a); return; }
  const t = traceBox(), d = describe(ev.name, a); thinkEl = null;
  const verb = h("span", { class: "v", text: d.doing }), res = h("span", { class: "r" });
  const body = h("div", { class: "body" }), el = h("details", { class: "step", "data-status": "run" }, h("summary", {}, ico(d.icon), verb, h("span", { class: "t" + (d.words ? " words" : ""), text: d.target, title: d.target }), res), body);
  el.addEventListener("toggle", () => { if (el.open && !body.dataset.f) { body.dataset.f = 1; body.prepend(...argBody(ev.name, a, raw)); } });
  t.body.append(el); t.n++;
  steps[ev.id] = { el, verb, res, body, d, a, name: ev.name, t0: Date.now(), trace: t };
  if (live) { setStatus(d.doing + (d.target ? " " : ""), d.target); t.lbl.textContent = "Working"; }
}
function toolEnd(ev) {
  const s = steps[ev.id]; if (!s || s.todo) return;
  s.el.dataset.status = ev.ok ? "ok" : "bad"; s.verb.textContent = s.d.done;
  const code = /^exit=(-?\d+)/.exec(ev.text || ""), badExit = code && code[1] !== "0";
  s.res.textContent = !ev.ok ? "failed" : badExit ? "exit " + code[1] : typeof ev.ms === "number" && ev.ms >= 1000 ? (ev.ms / 1000).toFixed(1) + " s" : "";
  if (!ev.ok || badExit) { s.trace.bad++; }
  if (!s.stream || !ev.ok) s.body.append(h("pre", { text: (ev.text || "").replace(/^exit=0\n--output--\n/, "") || "(no output)" }));
  if ((ev.text || "").length >= 1500) s.body.append(h("div", {}, h("a", { href: `/api/tool_result?session=${sid}&id=${encodeURIComponent(ev.id)}`, target: "_blank", rel: "noopener", class: "small", text: "Open the full output" })));
}
function drawPlan(a) {
  let items = a.todos; if (!Array.isArray(items)) return;
  if (a.merge && planEl) { const by = new Map(planEl.items.map(x => [String(x.id), { ...x }])); for (const t of items) by.set(String(t.id), { ...(by.get(String(t.id)) || {}), ...Object.fromEntries(Object.entries(t).filter(([, v]) => v)) }); items = [...by.values()]; }
  const done = items.filter(t => t.status === "completed" || t.status === "cancelled").length;
  const el = h("section", { class: "plan", "aria-label": "Plan" }, h("div", { class: "ph" }, "Plan", h("small", { text: `${done} of ${items.length} done` })),
    h("ol", {}, ...items.map(t => h("li", { class: t.status || "pending" }, h("i", {}, t.status === "completed" ? ico("tick") : null), h("span", { text: t.content || "" })))));
  if (planEl && planEl.el.isConnected) planEl.el.replaceWith(el); else { closeTrace(true); add(el); } planEl = { el, items };
}
function thinking(t) {
  if (!thinkEl) { const p = h("div", { class: "thought" }), b = traceBox(); const el = h("details", { class: "step" }, h("summary", {}, ico("brain"), h("span", { class: "v", text: "Thought about it" })), h("div", { class: "body" }, p)); b.body.append(el); thinkEl = { el, p }; }
  thinkEl.p.append(t); setStatus("Thinking", "");
}

/* ---------- chat stream ---------- */
function add(el) { mainEl.classList.remove("fresh"); $("#hello")?.remove(); msgs.append(el); toBottom(); return el; }
let live = null;
function liveAdd(t) {
  if (!live) { closeTrace(true); live = { el: add(h("div", { class: "msg asst live" }, h("div", { class: "bubble" }))), text: "", t: 0 }; }
  live.text += t; if (live.t) return;
  live.t = setTimeout(() => { if (!live) return; live.t = 0; live.el.firstChild.replaceChildren(...md(live.text).childNodes); toBottom(); }, live.text.length > 12000 ? 220 : 50);
}
function liveClear() { if (live) { clearTimeout(live.t); live.el.remove(); live = null; } }
function fileChips(files, remove) {
  return (files || []).map((f, i) => {
    const x = remove ? h("button", { class: "x", "aria-label": "Remove " + f.name, onclick: e => { e.stopPropagation(); remove(f); } }, ico("x")) : null;
    if (f.kind === "image" && (f.url || f.local)) return h("div", { class: "fchip pic" + (f.up ? " up" : ""), title: f.name, onclick: () => lightbox(f.url || f.local) }, h("img", { src: f.local || f.url, alt: f.name }), x);
    return h("div", { class: "fchip" + (f.up ? " up" : "") }, ico(f.kind === "audio" ? "speak" : "file"), h("div", {}, h("b", { text: f.name }), h("small", { text: f.up ? "Uploading" : kb(f.size || 0) })), x);
  });
}
function lightbox(src) { $("#lightbox img").src = src; $("#lightbox").classList.add("on"); }
function actions(kind, ev) {
  const k = [];
  if (kind === "user") { k.push(ib("copy", "Copy", e => copyText(ev.text, e.currentTarget))); if (typeof ev.idx === "number" && !ev.steer) k.push(ib("pen", "Edit and resend", e => editMsg(e.currentTarget.closest(".msg"), ev))); }
  else { k.push(ib("copy", "Copy", e => copyText(ev.text, e.currentTarget)), ib("redo", "Try again", () => retry()), ib("speak", "Read aloud", e => speak(ev.text, e.currentTarget))); }
  if (typeof ev.idx === "number" && kind !== "assistant") k.push(ib("bin", "Delete this message", () => deleteMsg(ev)));
  return h("div", { class: "acts" }, ...k);
}
function editMsg(el, ev) {
  if (busy) return toast("Wait for Omni to finish, or stop it first");
  const ta = h("textarea", { value: ev.text }), old = [...el.childNodes];
  const save = async () => { if (!ta.value.trim()) return; try { await api("/api/chat/edit", { session: sid, index: ev.idx, text: ta.value.trim() }); await loadChat(); } catch (e) { toast(e.message, 5000); } };
  ta.addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) save(); if (e.key === "Escape") { e.stopPropagation(); el.replaceChildren(...old); } });
  el.replaceChildren(h("div", { class: "editbox" }, ta, h("div", { class: "row" }, h("span", { class: "small", style: "flex:1", text: "Everything after this message is replaced." }), h("button", { text: "Cancel", onclick: () => el.replaceChildren(...old) }), h("button", { class: "primary", text: "Resend", onclick: save })))); ta.focus();
}
async function retry() { if (busy) return toast("Omni is still working"); try { await api("/api/chat/retry", { session: sid }); await loadChat(); } catch (e) { toast(e.message, 5000); } }
async function deleteMsg(ev) { if (!(await confirmDlg("Delete this message?", "Omni will no longer see it in this chat.", "Delete"))) return; try { await api("/api/message/delete", { session: sid, index: ev.idx }); loadChat(); } catch (e) { toast(e.message); } }

const QUIET = /^(waiting \d+s for|using fallback|Using an alternate|trying)/i;
function render(ev, isLive) {
  switch (ev.type) {
    case "assistant_delta": liveAdd(ev.text || ""); return;
    case "assistant_reset": liveClear(); return;
    case "thinking_delta": thinking(ev.text || ""); return;
    case "user": closeTrace(isLive); planEl = ev.steer ? planEl : null;
      return add(h("div", { class: "msg user" + (ev.steer ? " steer" : "") }, ev.files && ev.files.length ? h("div", { class: "files" }, ...fileChips(ev.files)) : null, ev.text ? h("div", { class: "bubble", text: ev.text }) : null, actions("user", ev)));
    case "assistant": liveClear(); closeTrace(isLive); return add(h("div", { class: "msg asst" }, h("div", { class: "bubble" }, ...md(ev.text).childNodes)));
    case "final": { liveClear(); closeTrace(isLive); if (!ev.text) return;
      if (/^\(stopped\b.*\)$/.test(ev.text)) return add(h("div", { class: "note", text: ev.text.includes("max_turns") ? ev.text.slice(1, -1) : "Stopped." }));
      const el = add(h("div", { class: "msg asst last" }, h("div", { class: "bubble" }, ...md(ev.text).childNodes), actions("final", ev)));
      msgs.querySelectorAll(".msg.last").forEach(m => m !== el && m.classList.remove("last"));
      if (mode === "plan") el.append(h("div", { class: "row planrow" }, h("button", { class: "primary", onclick: e => { e.currentTarget.parentElement.remove(); setMode("ask"); sendText("The plan is approved. Carry it out."); } }, "Go ahead with this plan"), h("button", { text: "Change the plan", onclick: () => { $("#inp").placeholder = "What should change in the plan?"; $("#inp").focus(); } })));
      if (isLive && store.get("omni_autospeak") === "1") speak(ev.text); return el; }
    case "tool": liveClear(); return toolStart(ev, isLive);
    case "tool_result": return toolEnd(ev);
    case "tool_stream": { const s = steps[ev.id]; if (!s) return; if (!s.stream) { s.stream = h("pre"); s.body.append(s.stream); s.el.open = true; } s.stream.append(ev.text); if (s.stream.childNodes.length > 400) s.stream.textContent = s.stream.textContent.slice(-40000); s.stream.scrollTop = s.stream.scrollHeight; toBottom(); return; }
    case "tool_image": { const t = trace || traceBox(); let box = t.body.lastElementChild; if (!box || !box.classList.contains("shots")) { box = h("div", { class: "shots" }); t.body.append(box); } box.append(h("img", { src: ev.url, alt: ev.text || "screenshot", loading: "lazy", onclick: () => lightbox(ev.url) })); return; }
    case "changes": return add(changesCard(ev));
    case "notice": { const t = (ev.text || "").replace(/^[↪✦\s]+/, ""); if (!t || /skill_save\(/.test(t)) return; if (QUIET.test(t)) { setStatus(/waiting/.test(t) ? "All keys are busy, waiting for one" : "Switching to another model", ""); return; }
      if (trace || busy) { const b = traceBox(); b.body.append(h("div", { class: "step" }, h("summary", { style: "cursor:default" }, ico("chev"), h("span", { class: "t words", text: t.trim() })))); toBottom(); return; } return add(h("div", { class: "note", text: t })); }
    case "progress": if (!busy) return; { const t = ev.title || ""; if (/^(Thinking|Finishing|Reviewing|Working|All keys|Waiting|Stopping)/.test(t)) setStatus(t.replace(/…$/, ""), /^All keys|^Waiting/.test(t) ? (ev.detail || "") : ""); } return;
    case "verify": return add(h("div", { class: "note verify", text: (ev.text || "").replace(/^⚠\s*/, "") }));
    case "route": lastRoute = ev; $("#modelBtn").title = "Answering with " + ev.model + " (key " + ev.provider + ")"; return;
    case "context": ctxRing(ev); return;
    case "title": setTitle(ev.text); loadSessions(); return;
    case "error": liveClear(); closeTrace(isLive); return add(h("div", { class: "note err" }, h("div", { text: ev.text || "Something went wrong." }), h("div", { class: "row" }, h("button", { text: "Try again", onclick: () => retry() }), h("button", { text: "See the log", onclick: () => openRight("logs") }))));
    case "approval": return askCard(ev);
    case "question": return askCard({ ...ev, question: true });
    case "approval_done": case "question_done": document.getElementById("ask-" + ev.id)?.remove(); setStatus("Working", ""); return;
  }
}
let lastRoute = null;
function ctxRing(ev) {
  const b = $("#ctx"), p = Math.min(1, ev.used / ev.limit); b.hidden = false; b.querySelector(".fg").setAttribute("stroke-dasharray", (p * 50.3).toFixed(1) + " 51"); b.classList.toggle("high", p > .85);
  b.title = `${Math.round(p * 100)}% of the working memory for this chat is used (about ${Math.round(ev.used / 1000)}k of ${Math.round(ev.limit / 1000)}k tokens). Older messages are summarised automatically.`;
}
function changesCard(ev) {
  const undo = async (path, btn) => {
    const n = path ? base(path) : ev.files.length + " file" + (ev.files.length > 1 ? "s" : "");
    if (!(await confirmDlg("Undo changes to " + n + "?", "The file goes back to how it was before this task.", "Undo"))) return;
    try { let r = await api("/api/changes/revert", { session: sid, turn: ev.turn, path }); if (r.conflicts.length) { if (!(await confirmDlg("Changed since then", r.conflicts.map(base).join(", ") + " was edited after this task. Undo anyway and lose those edits?", "Undo anyway"))) return; r = await api("/api/changes/revert", { session: sid, turn: ev.turn, path, force: true }); } toast("Undone"); el.remove(); const c = await api(`/api/changes?session=${sid}&turn=${ev.turn}`); if (c.files.length) add(changesCard({ turn: ev.turn, files: c.files })); } catch (e) { toast(e.message, 5000); }
  };
  const el = h("section", { class: "changes" }, h("div", { class: "ch" }, h("span", { text: ev.files.length === 1 ? "1 file changed" : ev.files.length + " files changed" }), h("button", { class: "ghost", onclick: () => openDiff(ev.turn) }, "Review"), h("button", { class: "ghost", onclick: () => undo() }, "Undo")),
    ...ev.files.slice(0, 8).map(f => h("button", { class: "cf", title: f.path, onclick: () => f.status !== "deleted" && /\.(html?|svg|png|jpe?g|gif|webp|pdf|md)$/i.test(f.name) ? openFile(f.path) : openDiff(ev.turn, f.path) }, ico("file"), h("span", { class: "nm", text: f.name }), h("span", { class: "plus", text: f.added ? "+" + f.added : "" }), h("span", { class: "minus", text: f.removed ? "-" + f.removed : "" }), h("span", { class: "st", text: f.status }))));
  return el;
}

/* approvals and questions: answered in place, above the message box */
function askCard(ev) {
  if (document.getElementById("ask-" + ev.id)) return;
  const done = () => document.getElementById("ask-" + ev.id)?.remove(); let card;
  if (ev.question) {
    const picked = new Set(), inp = h("input", { placeholder: ev.options && ev.options.length ? "Or type your own answer" : "Your answer", style: "flex:1" });
    const go = async a => { if (!a) return; done(); try { await api("/api/answer", { session: sid, id: ev.id, answer: a }); } catch (e) { toast(e.message); } };
    const send = () => go([...picked, inp.value.trim()].filter(Boolean).join("; "));
    card = h("div", { class: "askcard", id: "ask-" + ev.id, role: "group" }, h("h3", {}, h("span", { class: "lit" }), ev.text), ev.options && ev.options.length ? h("div", { class: "opts" }, ...ev.options.map(o => h("button", { text: o, onclick: e => { if (!ev.multi) return go(o); e.currentTarget.classList.toggle("on") ? picked.add(o) : picked.delete(o); } }))) : null, h("div", { class: "row" }, entrable(inp, send), h("button", { class: "primary", text: "Answer", onclick: send })));
  } else {
    const m = /^([^:\n]{3,60}):\s*([\s\S]+)$/.exec(ev.text || ""), say = async (allow, remember) => { done(); try { await api("/api/approve", { session: sid, id: ev.id, allow, remember }); } catch (e) { toast(e.message); } };
    const what = { "Run shell": "Run this command?", "Run Python": "Run this Python code?", "Read outside workspace": "Read a file outside the workspace?", "WRITE to outside workspace": "Change a file outside the workspace?" }[m && m[1]] || (m ? m[1] + "?" : "Allow this?");
    card = h("div", { class: "askcard", id: "ask-" + ev.id, role: "group", "data-approve": "1" }, h("h3", {}, h("span", { class: "lit" }), what), h("pre", { text: m ? m[2] : ev.text }), h("div", { class: "row" }, h("button", { class: "primary", text: "Allow", onclick: () => say(true) }), ev.tool ? h("button", { text: "Always allow in this chat", onclick: () => say(true, true) }) : null, h("button", { class: "danger", text: "Don't allow", onclick: () => say(false) })));
  }
  $("#ask").append(card); setStatus("Waiting for you", ""); if (document.activeElement !== $("#inp") || !$("#inp").value) card.querySelector("button.primary, .opts button")?.focus({ preventScroll: true });
  if (document.hidden && window.Notification && Notification.permission === "granted") new Notification("Omni needs you", { body: (ev.text || "").slice(0, 120) });
}

/* status line */
let st = { a: "", b: "", t0: 0, tm: 0 };
function setStatus(a, b) { if (!busy) return; st.a = a || st.a; st.b = b || ""; drawStatus(); }
function drawStatus() { const s = $("#status"); s.classList.toggle("on", busy); if (!busy) return s.replaceChildren(); s.replaceChildren(h("span", { class: "lit" }), h("span", { style: "white-space:nowrap", text: st.a || "Thinking" }), h("span", { class: "wt", text: st.b, hidden: !st.b }), h("span", { class: "el", style: "white-space:nowrap", text: clock(Math.max(0, Math.round((Date.now() - st.t0) / 1000))) })); }
function setBusy(b, elapsed) {
  if (b && !busy) { st = { a: "Thinking", b: "", t0: Date.now() - (elapsed || 0) * 1000, tm: setInterval(drawStatus, 1000) }; }
  if (!b) { clearInterval(st.tm); $("#ask").replaceChildren(); }
  busy = b; drawStatus(); syncSend();
}
async function poll() {
  const me = ++polling, mine = sid; let fails = 0;
  while (me === polling && mine === sid) {
    let d; try { d = await api(`/api/poll?session=${mine}&after=${cursor}&wait=15`); fails = 0; }
    catch (e) { if (me !== polling) return; if (/not authorised/.test(e.message) || ++fails >= 6) { setBusy(false); render({ type: "error", text: "Lost the connection to Omni: " + e.message }); return; } await new Promise(r => setTimeout(r, Math.min(800 * 2 ** fails, 8000))); continue; }
    if (me !== polling || mine !== sid) return;
    cursor = d.next; let done = false;
    for (const ev of d.events) { if (ev.type === "done") done = true; else if (ev.type === "user" && !ev.steer) continue; else try { render(ev, true); } catch (x) { console.error(x); } }
    if (done || (!d.busy && !d.events.length)) {
      liveClear(); closeTrace(true); setBusy(false); refreshKeys(); loadSessions(); loadShellJobs(); if (stageReload) stageReload();
      setTimeout(() => mine === sid && !busy && api(`/api/history?session=${mine}`).then(x => { if (mine === sid) { setTitle(x.title); loadSessions(); } }).catch(() => {}), 5000);
      if (document.hidden && window.Notification && Notification.permission === "granted") new Notification("Omni has finished", { body: chatTitle });
      return;
    }
  }
}
async function loadChat() {
  polling++; liveClear(); trace = planEl = thinkEl = null; for (const k in steps) delete steps[k]; $("#ask").replaceChildren(); msgs.replaceChildren(); $("#ctx").hidden = true; const mine = sid;
  try {
    const d = await api(`/api/history?session=${sid}`); if (mine !== sid) return;
    setTitle(d.title); mode = d.mode || "ask"; effort = d.effort || "balanced"; const m = mode; mode = "ask"; d.items.forEach(x => render(x, false)); mode = m; drawPicks();
    if (!d.items.length && !d.busy) hello(); cursor = d.cursor;
    if (d.busy) { setBusy(true, d.elapsed); if (d.live) liveAdd(d.live); poll(); } else { closeTrace(false); setBusy(false); }
    d.pending.forEach(p => askCard({ id: p.id, text: p.action, tool: p.tool, question: p.question, options: p.options, multi: p.multi }));
  } catch (e) { hello(); toast(e.message, 5000); }
  toBottom(true);
}
function hello() {
  mainEl.classList.add("fresh"); $("#hello")?.remove(); const ready = S ? (S.pools || []).reduce((n, p) => n + p.counts.ready, 0) : 1;
  msgs.replaceChildren(h("div", { id: "hello" }, h("h1", { text: "What needs doing?" }), ready ? null : h("div", { class: "setup" }, h("div", { text: "Omni needs a key for an AI service before it can start. A free Gemini or Groq key works." }), h("button", { class: "primary", text: "Add a key", onclick: () => openRight("keys") }))));
}

/* ---------- composer ---------- */
const inp = $("#inp"); let tray = [];
function autoGrow() { inp.style.height = "auto"; inp.style.height = Math.min(inp.scrollHeight, innerHeight * .42) + "px"; }
function syncSend() {
  const has = inp.value.trim() || tray.some(f => !f.up); $("#stop").hidden = !busy; $("#send").hidden = busy && !has; $("#send").disabled = !has || tray.some(f => f.up);
  $("#send").title = busy ? "Send while Omni works; it will take this into account" : "Send (Enter)";
}
function drawTray() { $("#tray").replaceChildren(...fileChips(tray, f => { tray = tray.filter(x => x !== f); drawTray(); })); syncSend(); }
function uploadOne(file, onDone) {
  return new Promise((res, rej) => {
    const x = new XMLHttpRequest(); x.open("POST", `/api/attach?session=${sid}&name=` + encodeURIComponent(file.name || "pasted.png")); x.setRequestHeader("X-Omni", "1");
    x.onload = () => { let d = {}; try { d = JSON.parse(x.responseText); } catch (_) {} x.status === 200 ? res(d) : rej(new Error(d.error || "HTTP " + x.status)); }; x.onerror = () => rej(new Error("the upload was interrupted")); x.send(file);
  });
}
async function attachFiles(files) {
  await Promise.all([...files].slice(0, 20).map(async f => {
    if (f.size > 50 * 1048576) return toast(f.name + " is over 50 MB");
    const pic = /^image\//.test(f.type) && !/svg/.test(f.type), row = { name: f.name || "pasted image.png", size: f.size, kind: pic ? "image" : "file", local: pic ? URL.createObjectURL(f) : "", up: true }; tray.push(row); drawTray();
    try { const d = await uploadOne(f); Object.assign(row, d, { up: false }); } catch (e) { tray = tray.filter(x => x !== row); toast(row.name + ": " + e.message, 5000); } drawTray();
  })); inp.focus({ preventScroll: true });
}
async function send() {
  const text = inp.value.trim(), files = tray.filter(f => !f.up); if ((!text && !files.length) || tray.some(f => f.up)) return;
  if (/^\/\w/.test(text) && !files.length && await slash(text)) return;
  inp.value = ""; inp.placeholder = "Describe a task, or ask anything"; tray = []; drawTray(); autoGrow(); store.set("omni_draft_" + sid, ""); closePop();
  await sendText(text, files) || (inp.value = text, tray = files, drawTray(), autoGrow());
}
async function sendText(text, files = []) {
  const steer = busy, body = { session: sid, text, files: files.map(f => ({ path: f.path, name: f.name })), mode, effort, steer };
  $("#starters").replaceChildren();
  try {
    const r = await api("/api/chat", body); if (r.queued) { toast("Added. Omni will take it into account at its next step."); return true; }
    render({ type: "user", text, idx: r.user_idx, files }, true); cursor = r.cursor; if (!chatTitle || chatTitle === "New chat") setTitle(text.slice(0, 60)); toBottom(true); setBusy(true); poll(); return true;
  } catch (e) { render({ type: "error", text: e.message }); return false; }
}
async function doStop() { try { await api("/api/stop", { session: sid }); setStatus("Stopping", ""); } catch (e) { toast(e.message); } }
$("#send").onclick = send; $("#stop").onclick = doStop; $("#attach").onclick = () => $("#fileIn").click();
$("#fileIn").onchange = e => { attachFiles([...e.target.files]); e.target.value = ""; };
inp.addEventListener("input", () => { autoGrow(); syncSend(); store.set("omni_draft_" + sid, inp.value); suggest(); });
inp.addEventListener("keydown", e => {
  if (e.isComposing) return;
  if (pop && pop.items) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); popMove(e.key === "ArrowDown" ? 1 : -1); return; }
    if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) { const b = pop.el.querySelector(".sel"); if (b) { e.preventDefault(); b.click(); return; } }
  }
  if (e.key === "Enter" && !e.shiftKey && !(matchMedia("(pointer:coarse)").matches && innerWidth < 700)) { e.preventDefault(); send(); }
});
/* paste and drop: files attach; a lone path stays a reference to the file on disk */
const PATHISH = /^(?:file:\/\/\/?\S.*|[A-Za-z]:\\[^\n"<>|]+|\/(?:Users|home|mnt|tmp|opt|var|etc|media|Volumes)\/[^\n"<>|]+)$/;
function asPath(t) { t = t.trim().replace(/^["']|["']$/g, ""); if (!PATHISH.test(t)) return null; if (/^file:/i.test(t)) { try { t = decodeURIComponent(new URL(t).pathname); if (/^\/[A-Za-z]:\//.test(t)) t = t.slice(1); } catch (_) { return null; } } return t; }
function insert(t) { const a = inp.selectionStart, b = inp.selectionEnd, v = inp.value, pre = v.slice(0, a), sp = pre && !/\s$/.test(pre) && !/^\s/.test(t) ? " " : ""; inp.value = pre + sp + t + v.slice(b); const c = (pre + sp + t).length; inp.setSelectionRange(c, c); inp.dispatchEvent(new Event("input")); inp.focus({ preventScroll: true }); }
function takeTransfer(dt) {
  if (dt.files && dt.files.length) { attachFiles([...dt.files]); return true; }
  const p = (dt.getData("text/uri-list") || "").split(/\r?\n/).filter(s => /^file:/i.test(s)).map(asPath).filter(Boolean), one = asPath(dt.getData("text/plain") || "");
  if (p.length || one) { insert((p.length ? p : [one]).map(x => `[local file: ${x}]`).join(" ") + " "); return true; }
  const t = dt.getData("text/plain") || ""; if (t.length > 20000) { attachFiles([new File([t], "pasted text.txt", { type: "text/plain" })]); return true; } return false;
}
inp.addEventListener("paste", e => { if (takeTransfer(e.clipboardData)) e.preventDefault(); });
let dragN = 0;
addEventListener("dragenter", e => { if ([...(e.dataTransfer?.types || [])].includes("Files")) { dragN++; $("#box").classList.add("drop"); } });
addEventListener("dragleave", () => { if (--dragN <= 0) { dragN = 0; $("#box").classList.remove("drop"); } });
addEventListener("dragover", e => e.preventDefault());
addEventListener("drop", e => { dragN = 0; $("#box").classList.remove("drop"); if (e.target.closest && e.target.closest("input, textarea") && e.target !== inp) return; e.preventDefault(); takeTransfer(e.dataTransfer); });

/* popovers: mode, effort, model, slash commands, @files */
let pop = null;
function closePop() { if (pop) { pop.el.remove(); pop.btn?.setAttribute("aria-expanded", "false"); pop = null; } }
function openPop(btn, kids, opt = {}) {
  const same = pop && pop.btn === btn && btn; closePop(); if (same) return null;
  const el = h("div", { class: "pop" + (opt.wide ? " wide" : ""), role: "menu" }, ...kids); $("#pops").append(el); btn?.setAttribute("aria-expanded", "true");
  if (btn) { const b = $("#box").getBoundingClientRect(), r = btn.getBoundingClientRect(); el.style.left = Math.max(0, Math.min(r.left - b.left - 4, b.width - el.offsetWidth)) + "px"; }
  pop = { el, btn, items: opt.items }; return el;
}
function popMove(d) { const b = [...pop.el.querySelectorAll("button")]; if (!b.length) return; let i = b.findIndex(x => x.classList.contains("sel")); b[i]?.classList.remove("sel"); i = (i + d + b.length) % b.length; b[i].classList.add("sel"); b[i].scrollIntoView({ block: "nearest" }); }
const popItem = (icon, title, sub, fn, on, one) => h("button", { class: on ? "on" : "", role: "menuitem", onclick: () => { closePop(); fn(); } }, icon ? ico(icon) : null, h("div", { class: one ? "oneline" : "" }, h("b", { text: title }), sub ? h("small", { text: sub }) : null), h("span", { class: "tick" }, ico("tick")));
document.addEventListener("pointerdown", e => { if (pop && !e.target.closest(".pop") && !(pop.btn && pop.btn.contains(e.target)) && e.target !== inp) closePop(); });
const MODES = { ask: ["hand", "Ask first", "Works on its own, and asks before commands or files outside the workspace"], plan: ["list", "Plan first", "Looks but changes nothing, then gives you a plan to approve"], auto: ["bolt", "Don't ask", "Runs commands and changes files without asking. For folders you can afford to lose"] };
const EFFORTS = { fast: ["Quick", "Shortest route to an answer"], balanced: ["Standard", "Checks code it changes"], deep: ["Thorough", "Thinks longer; a second pass reviews the result"], max: ["Maximum", "Up to two review rounds. Slowest, uses the most quota"] };
function drawPicks() {
  $("#modeBtn").dataset.mode = mode; $("#modeBtn").replaceChildren(ico(MODES[mode][0]), h("span", { text: MODES[mode][1] })); $("#modeBtn").title = "Permissions: " + MODES[mode][2];
  $("#effortBtn").replaceChildren(ico("gauge"), h("span", { text: EFFORTS[effort][0] })); $("#effortBtn").title = "Effort: " + EFFORTS[effort][1]; $("#autoBanner").classList.toggle("on", mode === "auto");
  const p = S && S.pools && S.pools[0]; $("#modelBtn").replaceChildren(h("span", { text: p ? base(p.model) || p.pool : "Choose a model" }), ico("drop"));
}
async function setMode(m, e) {
  if (m === "auto" && mode !== "auto" && !(await confirmDlg("Let Omni act without asking?", "In this chat it will run commands and change files straight away. A wrong command can delete things for good, so use this only in a folder you can afford to lose.", "Don't ask me"))) return;
  if (m) mode = m; if (e) effort = e; drawPicks(); try { await api("/api/mode", { session: sid, mode, effort }); } catch (x) { toast(x.message); }
}
$("#modeBtn").onclick = e => openPop(e.currentTarget, Object.entries(MODES).map(([k, v]) => popItem(v[0], v[1], v[2], () => setMode(k), k === mode)));
$("#effortBtn").onclick = e => openPop(e.currentTarget, Object.entries(EFFORTS).map(([k, v]) => popItem(null, v[0], v[1], () => setMode(null, k), k === effort)));
$("#autoOff").onclick = () => setMode("ask");
const SEES = /vision|[-_/]vl\b|omni|gemini|gemma-?[34]|gpt-4o|gpt-4\.1|gpt-[5-9]|claude|pixtral|llava|llama-?4|grok-[4-9]/i, NOTCHAT = /embed|whisper|tts|transcri|moderation|dall-e|imagen|veo|image-gen|realtime|rerank|guard/i;
$("#modelBtn").onclick = e => {
  if (!S || !S.pools.length) return openRight("keys");
  const box = h("div"), q = h("input", { placeholder: "Search models", "aria-label": "Search models" });
  const draw = () => { const f = q.value.toLowerCase(); box.replaceChildren(...S.pools.flatMap(p => {
    const all = [...new Set([p.model, ...p.fallbacks, ...(modelCache[p.pool] || [])])].filter(m => m && !NOTCHAT.test(m) && (!f || (p.pool + " " + m).toLowerCase().includes(f))), shown = all.slice(0, f ? 60 : 8);
    if (!shown.length) return []; return [h("div", { class: "gl", text: p.pool + (p.counts.ready ? "" : ", no key ready") + (all.length > shown.length ? `, ${all.length - shown.length} more in search` : "") }), ...shown.map(m => popItem(null, m, SEES.test(m) ? "Can see images" : "", async () => { try { await api("/api/model/pick", { pool: p.pool, model: m }); await refreshKeys(true); toast("Now using " + m); } catch (x) { toast(x.message, 5000); } }, p === S.pools[0] && m === p.model, true))]; }),
    popItem("gear", "Keys and models", "", () => openRight("keys"))); };
  q.addEventListener("input", draw); q.addEventListener("keydown", x => { if (x.key === "Enter") box.querySelector("button")?.click(); }); draw(); if (openPop(e.currentTarget, [q, box])) q.focus();
};
const BUILTIN = [["new", "Start a new chat", () => newChat()], ["plan", "Switch to Plan first", () => setMode("plan")], ["ask", "Switch to Ask first", () => setMode("ask")], ["compact", "Summarise older messages to free up memory", () => api("/api/chat/compact", { session: sid }).then(r => { toast(r.note, 5000); loadChat(); }).catch(e => toast(e.message))], ["model", "Choose a model", () => $("#modelBtn").click()], ["export", "Save this chat as a Markdown file", () => exportChat()], ["files", "Browse the workspace", () => openFiles()], ["settings", "Open settings", () => openRight("keys")]];
let cmds = [];
async function loadCommands() { try { cmds = (await api("/api/commands")).commands; } catch (_) {} }
async function slash(text) {
  const [w] = text.slice(1).split(/\s/), b = BUILTIN.find(x => x[0] === w); if (b && text.trim() === "/" + w) { inp.value = ""; autoGrow(); syncSend(); b[2](); return true; }
  if (cmds.some(c => c.name === w)) return false;
  if (/^(providers|keys|add|addkeys|model|models|fallback|strategy|modelmode|preference|automodel|use|order|remove|removepool|test|revive|refresh|keymodel|autodetect|workspace|bgauto|killall|memory|skills|mcp|config|help)$/.test(w)) {
    inp.value = ""; autoGrow(); try { const r = await api("/api/command", { line: text }); add(h("div", { class: "note out", text: r.text })); refreshKeys(true); } catch (e) { toast(e.message, 5000); } return true;
  } return false;
}
let atSeq = 0;
async function suggest() {
  const v = inp.value.slice(0, inp.selectionStart); let m;
  if ((m = /^\/([\w:.\-]*)$/.exec(v))) {
    const q = m[1].toLowerCase(), rows = [...BUILTIN.map(b => ({ name: b[0], hint: b[1], run: b[2] })), ...cmds].filter(c => c.name.toLowerCase().includes(q)).slice(0, 30); if (!rows.length) return closePop();
    closePop(); openPop(null, rows.map(c => popItem(c.kind === "skill" ? "book" : c.run ? "chev" : "file", "/" + c.name, c.hint, () => { if (c.run) { inp.value = ""; autoGrow(); syncSend(); c.run(); } else { inp.value = "/" + c.name + " "; autoGrow(); syncSend(); inp.focus(); } }, false, true)), { wide: true, items: true }); popMove(1); return;
  }
  if ((m = /(?:^|\s)@([^\s@]*)$/.exec(v))) {
    const n = ++atSeq; let list = []; try { list = await api("/api/files?q=" + encodeURIComponent(m[1])); } catch (_) {} if (n !== atSeq) return; closePop(); if (!list.length) return;
    openPop(null, list.slice(0, 30).map(f => popItem("file", base(f.path), f.path.includes("/") ? f.path : "", () => { const a = inp.selectionStart, s = inp.value.slice(0, a).replace(/@[^\s@]*$/, "`" + f.path + "` "); inp.value = s + inp.value.slice(a); inp.setSelectionRange(s.length, s.length); syncSend(); inp.focus(); }, false, true)), { wide: true, items: true }); popMove(1); return;
  }
  if (pop && pop.items) closePop();
}
async function exportChat() {
  const d = await api(`/api/history?session=${sid}`), out = ["# " + (d.title || "Chat"), ""];
  for (const e of d.items) { if (e.type === "user") out.push("## You", "", e.text, ""); else if (e.type === "final" || e.type === "assistant") out.push("## Omni", "", e.text, ""); else if (e.type === "tool") { let a = {}; try { a = JSON.parse(e.text); } catch (_) {} const x = describe(e.name, a); out.push(`- ${x.done} ${x.target}`); } }
  const a = h("a", { href: URL.createObjectURL(new Blob([out.join("\n")], { type: "text/markdown" })), download: (d.title || "chat").replace(/[^\w\- ]+/g, "").slice(0, 60) + ".md" }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/* ---------- voice ----------
   Recording goes to the best speech service you have a key for (Groq, OpenAI,
   Gemini). While you talk, the browser's own recognition shows a live preview
   where it exists. With no usable key, the browser's recognition is the result. */
const SR = window.SpeechRecognition || window.webkitSpeechRecognition; let rec = null;
const vlang = () => store.get("omni_lang") || "";
async function voiceStart() {
  if (rec) return voiceStop(true);
  const cloud = !!(S && S.voice && S.voice.ok), phone = matchMedia("(pointer:coarse)").matches, r = rec = { cloud, chunks: [], finals: "", interim: "", t0: Date.now(), quiet: 0, spoke: false };
  if (!cloud && !SR) { rec = null; if (await confirmDlg("Voice typing needs a key", "This browser has no speech recognition of its own. Add a free Groq key and Omni will use it for fast, accurate voice typing.", "Add a key")) openRight("keys"); return; }
  if (cloud) {
    if (!navigator.mediaDevices?.getUserMedia) { rec = null; return toast("Browsers only allow the microphone on localhost or https addresses. Open Omni at http://localhost on this computer, or put it behind https.", 9000); }
    try { r.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } }); }
    catch (e) { rec = null; return toast(e.name === "NotAllowedError" ? "The microphone is blocked. Allow it from the icon in the address bar, then try again." : e.name === "NotFoundError" ? "No microphone was found." : "The microphone could not be opened: " + e.message, 7000); }
    if (rec !== r) return r.stream.getTracks().forEach(t => t.stop());
    r.mr = new MediaRecorder(r.stream); r.mr.ondataavailable = e => e.data.size && r.chunks.push(e.data); r.mr.start(500);
    r.ac = new AudioContext(); r.an = r.ac.createAnalyser(); r.an.fftSize = 512; r.ac.createMediaStreamSource(r.stream).connect(r.an);
  }
  if (SR && (!cloud || (!phone && store.get("omni_livepreview") !== "0"))) {
    const s = r.sr = new SR(); s.continuous = true; s.interimResults = true; s.lang = vlang() || navigator.language || "en-US";
    s.onresult = e => { r.interim = ""; for (let i = e.resultIndex; i < e.results.length; i++) { const t = e.results[i][0].transcript; if (e.results[i].isFinal) r.finals += t; else r.interim += t; } preview(r); };
    s.onerror = e => { if (e.error === "not-allowed" || e.error === "service-not-allowed") { r.sr = null; if (!cloud) { voiceEnd(); toast("The microphone is blocked. Allow it from the icon in the address bar, then try again.", 7000); } } else if (e.error === "network" && !cloud) { voiceEnd(); toast("This browser's speech service cannot be reached. Add a free Groq key in Settings for dependable voice typing.", 8000); } };
    s.onend = () => { if (rec === r && r.sr) try { s.start(); } catch (_) {} }; try { s.start(); } catch (_) { r.sr = null; }
  }
  r.before = inp.value; r.at = inp.selectionStart; $("#box").classList.add("rec"); wave(r);
}
function preview(r) { const t = (r.finals + r.interim).trim(), pre = r.before.slice(0, r.at); inp.value = pre + (pre && t && !/\s$/.test(pre) ? " " : "") + t + r.before.slice(r.at); autoGrow(); }
function wave(r) {
  const c = $("#voice canvas"), g = c.getContext("2d"), hist = []; const buf = r.an ? new Uint8Array(r.an.fftSize) : null; let last = 0;
  const tick = now => {
    if (rec !== r) return; requestAnimationFrame(tick); if (now - last < 55) return; last = now; const W = c.width = c.clientWidth * devicePixelRatio, H = c.height = c.clientHeight * devicePixelRatio;
    let v = .12; if (buf) { r.an.getByteTimeDomainData(buf); let s = 0; for (const b of buf) s += (b - 128) ** 2; v = Math.min(1, Math.sqrt(s / buf.length) / 26); } hist.push(v);
    const step = 5 * devicePixelRatio, n = Math.floor(W / step); if (hist.length > n) hist.splice(0, hist.length - n); g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--lamp"); hist.forEach((x, i) => { const hh = Math.max(3 * devicePixelRatio, x * H); g.fillRect(W - (hist.length - i) * step, (H - hh) / 2, 3 * devicePixelRatio, hh); });
    const sec = Math.floor((Date.now() - r.t0) / 1000); $("#voice .el").textContent = Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
    if (v > .16) { r.spoke = true; r.quiet = now; } if (buf && r.spoke && store.get("omni_autostop") === "1" && now - r.quiet > 2200) voiceStop(true); if (sec > 700) voiceStop(true);
  }; requestAnimationFrame(tick);
}
function voiceEnd() { const r = rec; if (!r) return null; rec = null; $("#box").classList.remove("rec"); try { r.sr && r.sr.stop(); } catch (_) {} r.stream && r.stream.getTracks().forEach(t => t.stop()); r.ac && r.ac.close(); return r; }
async function toWav(blob) {
  const ac = new AudioContext(), src = await ac.decodeAudioData(await blob.arrayBuffer()); ac.close();
  const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(src.duration * 16000)), 16000), n = off.createBufferSource(); n.buffer = src; n.connect(off.destination); n.start(); const d = (await off.startRendering()).getChannelData(0);
  const b = new ArrayBuffer(44 + d.length * 2), v = new DataView(b), w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + d.length * 2, true); w(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, d.length * 2, true);
  for (let i = 0; i < d.length; i++) v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, d[i])) * 32767, true); return new Blob([b], { type: "audio/wav" });
}
async function voiceStop(keep) {
  const r = rec; if (!r) return; const mr = r.mr, stopped = mr && mr.state !== "inactive" ? new Promise(res => { mr.onstop = res; mr.stop(); }) : null; await stopped; if (rec !== r) return; voiceEnd();
  if (!keep) { inp.value = r.before; autoGrow(); syncSend(); return; }
  let text = (r.finals + r.interim).trim();
  if (r.cloud) {
    const btn = $("#micBtn"); btn.disabled = true; btn.replaceChildren(h("span", { class: "lit" })); inp.placeholder = "Writing down what you said";
    try {
      const wav = await toWav(new Blob(r.chunks, { type: mr.mimeType })), q = new URLSearchParams({ name: "speech.wav", lang: vlang(), hints: "1" });
      const x = await fetch("/api/transcribe?" + q, { method: "POST", headers: { "X-Omni": "1" }, body: wav }), d = await x.json(); if (!x.ok) throw new Error(d.error); text = d.text || "";
      if (!text) toast("No speech was heard. Check that the right microphone is selected.", 5000);
    } catch (e) { toast((text ? "Used the browser's own transcript. " : "") + "Speech service: " + e.message, 7000); }
    btn.disabled = false; btn.replaceChildren(ico("mic")); inp.placeholder = "Describe a task, or ask anything";
  }
  r.finals = text; r.interim = ""; preview(r); const at = inp.value.length - r.before.slice(r.at).length; inp.focus(); inp.setSelectionRange(at, at); inp.dispatchEvent(new Event("input")); if (text && store.get("omni_autosend") === "1") send();
}
$("#micBtn").onclick = voiceStart; $("#voiceDone").onclick = () => voiceStop(true); $("#voiceCancel").onclick = () => voiceStop(false);
let speaking = null;
function speak(text, btn) {
  if (!window.speechSynthesis) return toast("This browser cannot read aloud"); const same = speaking === text; speechSynthesis.cancel(); speaking = null; if (same) return;
  const plain = text.replace(/```[\s\S]*?```/g, " (code left out) ").replace(/\|?\s*:?-{2,}:?\s*\|[^\n]*/g, "").replace(/[*_#`>|]/g, " ").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/https?:\/\/\S+/g, "link"); speaking = text;
  const lang = vlang() || (/[\u0980-\u09ff]/.test(plain) ? "bn-IN" : /[\u0900-\u097f]/.test(plain) ? "hi-IN" : ""), vs = speechSynthesis.getVoices(), want = store.get("omni_voice"), v = vs.find(x => x.name === want) || (lang && vs.find(x => x.lang.replace("_", "-").startsWith(lang.slice(0, 2))));
  for (const part of plain.match(/[^.!?।\n]+[.!?।\n]*/g) || [plain]) { if (!part.trim()) continue; const u = new SpeechSynthesisUtterance(part.trim()); if (v) { u.voice = v; u.lang = v.lang; } else if (lang) u.lang = lang; speechSynthesis.speak(u); }
}

/* ---------- stage: previews, diffs, files ---------- */
let stageReload = null;
function stage(title, node, acts = [], reload = null) { $("#sttitle").textContent = title; $("#stacts").replaceChildren(...acts); $("#stbody").replaceChildren(node); $("#app").classList.add("stageopen"); stageReload = reload; }
function closeStage() { $("#app").classList.remove("stageopen"); $("#stbody").replaceChildren(); stageReload = null; }
$("#stclose").onclick = closeStage;
const frame = url => h("iframe", { src: url, sandbox: "allow-scripts allow-popups allow-forms allow-modals allow-downloads", title: "Preview" });
async function previewContent(content, kind) { try { const r = await api("/api/preview", { content, kind }); const f = frame(r.url); stage(kind === "mermaid" ? "Diagram" : "Preview", f, [ib("redo", "Reload", () => { f.src = r.url; }), ib("ext", "Open in a new tab", () => window.open(r.url, "_blank", "noopener"))]); } catch (e) { toast(e.message, 5000); } }
async function openFile(path) {
  const ws = (S && S.workspace) || ""; let rel = path.trim().replace(/^file:\/\//, ""); const n = s => s.replace(/\\/g, "/"); if (n(rel).toLowerCase().startsWith(n(ws).toLowerCase() + "/")) rel = rel.slice(ws.length + 1); rel = n(rel).replace(/^\.\//, "");
  const url = "/api/file?path=" + encodeURIComponent(rel), dl = ib("dl", "Download", () => { h("a", { href: url, download: base(rel) }).click(); }), name = base(rel);
  try {
    if (/\.(html?|pdf|svg)$/i.test(rel)) { const r = await api("/api/preview", { path: rel }), f = /pdf$/i.test(rel) ? h("iframe", { src: r.url, title: name }) : frame(r.url); return stage(name, f, [ib("redo", "Reload", () => { f.src = r.url; }), ib("ext", "Open in a new tab", () => window.open(r.url, "_blank", "noopener")), dl], () => { f.src = r.url; }); }
    if (/\.(png|jpe?g|gif|webp|ico|bmp)$/i.test(rel)) { const u = () => url + "&inline=1&t=" + Date.now(), im = h("img", { src: u(), alt: name }); return stage(name, h("div", { class: "imgwrap" }, im), [dl], () => { im.src = u(); }); }
    if (/\.(docx|xlsx|pptx|zip|exe|mp[34]|wav)$/i.test(rel)) return h("a", { href: url, download: name }).click();
    const load = async () => { const r = await fetch(url + "&inline=1", { headers: { "X-Omni": "1" } }); if (!r.ok) throw new Error("no file called " + rel + " in the workspace"); const t = await r.text(); return h("div", { class: "pad msg asst" }, h("div", { class: "bubble" }, ...(/\.(md|markdown)$/i.test(rel) ? md(t).childNodes : [codeBlock(t.slice(0, 400000), name.split(".").pop(), true)]))); };
    stage(name, await load(), [dl], async () => { try { $("#stbody").replaceChildren(await load()); } catch (_) {} });
  } catch (e) { toast(e.message, 5000); }
}
async function openDiff(turn, only) {
  try { const d = await api(`/api/changes?session=${sid}&turn=${turn}`); let first;
    const node = h("div", {}, ...d.files.map(f => { const s = h("section", { class: "fsec" }, h("div", { class: "hd" }, h("span", { text: f.name, title: f.path }), h("span", { class: "plus", text: "+" + f.added }), h("span", { class: "minus", text: "-" + f.removed }), f.status !== "deleted" ? h("button", { class: "ghost", text: "Open", onclick: () => openFile(f.path) }) : null), f.binary ? h("div", { class: "pad small", text: "This is not a text file, so there is no line by line view." }) : h("div", { class: "diff" }, ...(f.diff || "").split("\n").map(l => h("div", { class: l[0] === "+" ? "a" : l[0] === "-" ? "d" : l.startsWith("@@") ? "h" : "", text: l || " " })))); if (f.path === only) first = s; return s; }));
    stage("Changes", d.files.length ? node : h("div", { class: "pad small", text: "Nothing left to show. These changes were undone." })); first && first.scrollIntoView();
  } catch (e) { toast(e.message); }
}
async function openFiles() {
  $("#app").classList.remove("leftopen"); const q = h("input", { type: "search", placeholder: "Search files", style: "width:100%" }), list = h("div", { style: "margin-top:8px" }); let tm;
  const load = async () => { try { const f = await api("/api/files?q=" + encodeURIComponent(q.value.trim())); list.replaceChildren(...(f.length ? f.slice(0, 300).map(x => h("button", { class: "frow", title: x.path, onclick: () => openFile(x.path) }, ico("file"), h("span", { text: x.path }), h("small", { text: kb(x.size) }))) : [h("div", { class: "small pad", text: q.value ? "No file matches." : "This folder is empty. Files Omni makes will show up here." })])); } catch (e) { list.textContent = e.message; } };
  q.oninput = () => { clearTimeout(tm); tm = setTimeout(load, 200); }; stage("Files in " + base(S && S.workspace), h("div", { class: "pad" }, q, list), [], load); load();
}
(() => { const z = $("#rzStage"), root = document.documentElement, set = w => { w = Math.round(Math.max(340, Math.min(w, innerWidth - 460))); root.style.setProperty("--stage", w + "px"); store.set("omni_stage", w); }; const s = parseInt(store.get("omni_stage")); if (s) set(s);
  z.addEventListener("pointerdown", e => { e.preventDefault(); z.setPointerCapture(e.pointerId); z.classList.add("drag"); document.body.classList.add("resizing"); const mv = x => set(innerWidth - x.clientX), up = () => { z.classList.remove("drag"); document.body.classList.remove("resizing"); z.removeEventListener("pointermove", mv); }; z.addEventListener("pointermove", mv); z.addEventListener("pointerup", up, { once: true }); z.addEventListener("pointercancel", up, { once: true }); });
  z.addEventListener("keydown", e => { const w = $("#stage").offsetWidth; if (e.key === "ArrowLeft") set(w + 30); if (e.key === "ArrowRight") set(w - 30); }); })();

/* ---------- sidebar ---------- */
let sessionsCache = [];
async function loadSessions() { const q = $("#sessSearch").value.trim(); try { sessionsCache = await api("/api/sessions" + (q ? "?q=" + encodeURIComponent(q) : "")); renderSessions(); } catch (_) {} }
function renderSessions() {
  const box = $("#sessions"), now = new Date(), day = new Date(now.getFullYear(), now.getMonth(), now.getDate()) / 1000, out = []; let lab = "";
  for (const s of sessionsCache) {
    const l = s.mtime >= day ? "Today" : s.mtime >= day - 86400 ? "Yesterday" : s.mtime >= day - 6 * 86400 ? "Earlier this week" : "Older"; if (l !== lab) out.push(h("div", { class: "daylabel", text: lab = l }));
    out.push(h("div", { class: "sess" + (s.id === sid ? " on" : ""), tabindex: "0", role: "link", onclick: () => switchTo(s.id), onkeydown: e => { if (e.key === "Enter" && e.target === e.currentTarget) switchTo(s.id); } }, h("span", { class: "nm", text: s.title, title: s.title }), s.busy ? h("span", { class: "lit", title: "Working" }) : null,
      ib("pen", "Rename", async e => { e.stopPropagation(); const t = await promptDlg("Rename chat", "", s.title); if (t && t.trim()) { await api("/api/session/rename", { session: s.id, title: t.trim() }).catch(x => toast(x.message)); if (s.id === sid) setTitle(t.trim()); loadSessions(); } }),
      ib("bin", "Delete", async e => { e.stopPropagation(); if (!(await confirmDlg("Delete this chat?", "“" + s.title + "” and the files attached to it are removed for good. Files in your workspace stay.", "Delete"))) return; await api("/api/session/delete", { session: s.id }).catch(x => toast(x.message)); if (s.id === sid) newChat(); else loadSessions(); })));
  }
  box.replaceChildren(...(out.length ? out : [h("div", { class: "daylabel", text: $("#sessSearch").value ? "No chat matches." : "" })]));
}
function switchTo(id) { if (rec) voiceStop(false); store.set("omni_draft_" + sid, inp.value); sid = id; store.set("omni_sid", sid); $("#app").classList.remove("leftopen"); tray = []; drawTray(); setBusy(false); inp.value = store.get("omni_draft_" + sid) || ""; autoGrow(); syncSend(); loadChat(); renderSessions(); if (!matchMedia("(pointer:coarse)").matches) inp.focus({ preventScroll: true }); }
function newChat() { const m = mode === "auto" ? "ask" : mode; switchTo(rid()); mode = m; }
let _st; $("#sessSearch").addEventListener("input", () => { clearTimeout(_st); _st = setTimeout(loadSessions, 220); });
async function loadShellJobs() {
  const box = $("#jobs"); let d; try { d = await api("/api/shell_jobs"); } catch (_) { return; } const jobs = d.jobs || []; box.hidden = !jobs.length; if (!jobs.length) return;
  box.replaceChildren(h("div", { class: "daylabel", style: "padding-top:4px", text: "Running in the background" }), ...jobs.map(j => h("div", { class: "sess", style: "cursor:default", title: j.cmd }, j.alive ? h("span", { class: "lit" }) : ico("tick"), h("span", { class: "nm", text: j.cmd }), ib("file", "Show its output", async () => { const r = await fetch("/api/shell_jobs/log?job_id=" + j.id, { headers: { "X-Omni": "1" } }); stage(j.cmd, h("pre", { class: "logbox pad", text: (await r.text()) || "(nothing yet)" }), [], null); }), j.alive ? ib("stop", "Stop it", async () => { if (await confirmDlg("Stop this job?", j.cmd, "Stop it")) { await api("/api/shell_jobs/kill", { job_id: j.id }).catch(e => toast(e.message)); loadShellJobs(); } }) : null)));
}

/* ---------- settings frame ---------- */
const TABS = [["keys", "Models and keys", "bolt"], ["voice", "Voice", "mic"], ["behave", "Behaviour", "hand"], ["memory", "Memory", "brain"], ["skills", "Skills", "book"], ["mcp", "Connectors", "plug"], ["schedules", "Schedules", "clock"], ["gateway", "Gateway", "globe"], ["insights", "Activity", "chart"], ["logs", "Log", "term"]];
for (const [id, label, icon] of TABS) { $(".snav").append(h("button", { class: "navbtn", role: "tab", id: "tab-" + id, "data-tab": id, "aria-controls": "pane-" + id, onclick: () => openRight(id) }, ico(icon), label)); $(".smain").append(h("div", { class: "pane", id: "pane-" + id, role: "tabpanel", "aria-labelledby": "tab-" + id })); }
function openRight(tab) {
  if (tab === "files") return openFiles(); $("#app").classList.remove("leftopen"); $("#settings").classList.add("on"); $("#rtitle").textContent = TABS.find(t => t[0] === tab)[1];
  document.querySelectorAll(".snav [data-tab]").forEach(b => { const on = b.dataset.tab === tab; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); b.tabIndex = on ? 0 : -1; if (on) b.scrollIntoView({ block: "nearest", inline: "nearest" }); }); document.querySelectorAll(".pane").forEach(p => p.classList.toggle("on", p.id === "pane-" + tab));
  ({ keys: () => refreshKeys(true), mcp: () => refreshKeys(true).then(renderMcp), memory: loadMemory, skills: loadSkills, gateway: loadGateway, schedules: loadSchedules, insights: loadInsights, voice: loadVoice, behave: loadBehave, logs: loadLogs })[tab]();
}
const closeSettings = () => { $("#settings").classList.remove("on"); loadCommands(); };
$(".snav").addEventListener("keydown", e => { const t = [...document.querySelectorAll(".snav [data-tab]")], i = t.indexOf(document.activeElement); let j = null; if (i < 0) return; if (/Arrow(Right|Down)/.test(e.key)) j = (i + 1) % t.length; else if (/Arrow(Left|Up)/.test(e.key)) j = (i - 1 + t.length) % t.length; else if (e.key === "Home") j = 0; else if (e.key === "End") j = t.length - 1; if (j === null) return; e.preventDefault(); t[j].focus(); t[j].click(); });
const optRow = (title, sub, ctl) => h("label", { class: "opt" }, h("div", {}, h("b", { text: title }), h("span", { class: "small", text: sub })), ctl);
const sw = (on, fn) => h("input", { type: "checkbox", class: "sw", role: "switch", checked: !!on, onchange: e => fn(e.target.checked) });
const pref = (k, def) => sw((store.get(k) ?? def) === "1", v => store.set(k, v ? "1" : "0"));
function loadVoice() {
  const v = (S && S.voice) || { ok: false }, L = [["", "Detect automatically"], ["en-IN", "English (India)"], ["en-US", "English (US)"], ["en-GB", "English (UK)"], ["bn-IN", "Bengali"], ["hi-IN", "Hindi"], ["ta-IN", "Tamil"], ["te-IN", "Telugu"], ["mr-IN", "Marathi"], ["gu-IN", "Gujarati"], ["pa-IN", "Punjabi"], ["ur-IN", "Urdu"], ["es-ES", "Spanish"], ["fr-FR", "French"], ["de-DE", "German"], ["pt-BR", "Portuguese"], ["it-IT", "Italian"], ["ru-RU", "Russian"], ["ar-SA", "Arabic"], ["zh-CN", "Chinese"], ["ja-JP", "Japanese"], ["ko-KR", "Korean"]];
  $("#pane-voice").replaceChildren(h("div", { class: "card" }, h("h3", { text: v.ok ? "Speech is written down by " + v.engine : "Using the browser's own recognition" }), h("div", { class: "small", text: v.ok ? `Recordings go to ${v.engine} (${v.model}) with the key you already added. Nothing is downloaded, and Omni does not keep the audio.` : (SR ? "It works right away, but accuracy varies and the audio goes to the browser's maker. " : "This browser has none, so voice typing is off for now. ") + "Add a free Groq key for the most accurate result." }), v.ok ? null : h("div", { class: "row" }, h("button", { class: "primary", text: "Add a key", onclick: () => openRight("keys") }))),
    h("div", { class: "card" }, optRow("Language", "Pick one if the wrong language is detected", h("select", { onchange: e => store.set("omni_lang", e.target.value) }, ...L.map(([k, t]) => h("option", { value: k, text: t, selected: k === vlang() })))), optRow("Show words while I speak", "A live preview from the browser; the accurate text replaces it when you finish", pref("omni_livepreview", "1")), optRow("Stop when I pause", "Ends the recording after about two seconds of silence", pref("omni_autostop", "0")), optRow("Send straight away", "Sends the message as soon as it is written down", pref("omni_autosend", "0"))),
    h("div", { class: "card" }, optRow("Read answers aloud", "Speaks every finished answer with your device's voice", pref("omni_autospeak", "0")), window.speechSynthesis ? optRow("Voice", "Voices come from your device", h("select", { onchange: e => store.set("omni_voice", e.target.value) }, h("option", { value: "", text: "Match the language" }), ...speechSynthesis.getVoices().map(x => h("option", { value: x.name, text: x.name + " (" + x.lang + ")", selected: x.name === store.get("omni_voice") })))) : null));
}
function loadBehave() {
  const setTheme = t => { store.set("omni_theme", t); applyTheme(); };
  $("#pane-behave").replaceChildren(h("div", { class: "card" }, optRow("Appearance", "", h("select", { onchange: e => setTheme(e.target.value) }, ...[["", "Match my device"], ["light", "Light"], ["dark", "Dark"]].map(([k, t]) => h("option", { value: k, text: t, selected: k === (store.get("omni_theme") || "") })))), optRow("Tell me when Omni finishes or needs me", "A system notification, only while this tab is in the background", sw(window.Notification && Notification.permission === "granted", async on => { if (on) { const p = window.Notification ? await Notification.requestPermission() : "denied"; if (p !== "granted") { toast("Notifications are blocked for this page in the browser"); loadBehave(); } } else toast("Turn it off from the browser's site settings"); }))),
    h("div", { class: "card" }, optRow("Fact-check answers", "A second look flags claims that no file, command or page backs up. Uses one extra request per answer", sw(S && S.strict, on => act(() => api("/api/strict", { on })))), optRow("Run commands in the background", "Commands detach by default and survive Stop", sw(S && S.shell_bg_default, on => act(() => api("/api/shell_bg", { on })))), optRow("Learn from finished tasks", "Keeps useful procedures as skills and remembers your preferences", sw(S && S.reflect, on => act(() => api("/api/insights/reflect", { on }))))),
    h("div", { class: "card" }, h("h3", { text: "Make it yours" }), h("div", { class: "small" }, "Project rules go in ", h("code", { text: "AGENTS.md" }), " in the workspace. Your own slash commands are Markdown files in ", h("code", { text: ".omni/commands/" }), ". Personality goes in ", h("code", { text: "data/SOUL.md" }), ", and hooks that run around tool calls in ", h("code", { text: "data/hooks.json" }), ". The README has examples.")));
}
async function loadLogs() { const p = $("#pane-logs"); try { const d = await api("/api/logs/tail?n=500"); p.replaceChildren(h("div", { class: "row" }, h("button", { text: "Refresh", onclick: loadLogs }), h("button", { text: "Copy", onclick: () => copyText((d.lines || []).join("\n")) })), h("pre", { class: "logbox", text: (d.lines || []).join("\n") || "Nothing has been logged yet." })); p.scrollTop = p.scrollHeight; } catch (e) { p.textContent = e.message; } }
function applyTheme() { const t = store.get("omni_theme"); if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; }
applyTheme();

/* ---------- settings panels ---------- */
async function act(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) toast(typeof okMsg === "function" ? okMsg(r) : okMsg);
    await refreshKeys(true);
    return r;
  } catch (e) { toast(e.message, 6000); }
}

function snapshotInputs() {
  const snap = {}, pane = $("#pane-keys");
  if (!pane) return snap;
  pane.querySelectorAll("[data-persist]").forEach(el => { snap[el.dataset.persist] = el.value; });
  return snap;
}
function restoreInputs(snap) {
  const pane = $("#pane-keys");
  if (!pane) return;
  pane.querySelectorAll("[data-persist]").forEach(el => { if (snap[el.dataset.persist] !== undefined) el.value = snap[el.dataset.persist]; });
}

async function refreshKeys(force, keepFocus = true, lite = true) {
  const pane = $("#pane-keys");
  if (!force && keepFocus && pane.contains(document.activeElement) && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
  const url = lite ? "/api/state?lite=1" : "/api/state";
  try { S = await api(url); } catch (e) { return; }
  for (const p of S.pools || []) {
    if (!modelCache[p.pool] && p.keys && p.keys.length && Array.isArray(p.keys[0].models) && p.keys[0].models.length) {
      modelCache[p.pool] = p.keys[0].models;
    }
  }
  $("#wsChip").replaceChildren(ico("folder"), h("span", { text: base(S.workspace) || S.workspace })); $("#wsChip").title = "Omni works in " + S.workspace + ". Click to change.";
  renderKeys(); drawPicks(); updateSideStatus();
}

function fmtUsedAt(ts) {
  if (!ts) return "";
  const sec = Math.max(1, Math.round(Date.now() / 1000 - ts));
  return "used " + timeAgo(sec);
}

function updateSideStatus() {
  const p = S.pools || [], ready = p.reduce((n, x) => n + x.counts.ready, 0), total = p.reduce((n, x) => n + x.keys.length, 0), el = $("#sideStatus");
  el.textContent = !total ? "no keys" : ready === total ? "" : `${ready} of ${total} keys ready`;
}
function renderKeys() {
  return withFocus(_renderKeysInner);
}
function _renderKeysInner() {
  const pane = $("#pane-keys");
  const openKeys = new Set([...pane.querySelectorAll("details.kl")].filter(d => d.open).map(d => d.dataset.pool));
  const savedScroll = pane.scrollTop;
  const savedInputs = snapshotInputs();
  pane.replaceChildren();
  if (S.load_error) pane.append(h("div", { class: "note err", text: S.load_error }));

  if (!S.pools.length) pane.append(addServiceCard(savedInputs));
  S.pools.forEach((p, i) => pane.append(poolCard(p, i, openKeys.has(p.pool), savedInputs)));
  if (S.pools.length) pane.append(addServiceCard(savedInputs));
  if (S.pools.length) pane.append(h("div", { class: "card" }, h("h3", { text: "How keys and models are chosen" }),
    h("div", { class: "opt" }, h("div", {}, h("b", { text: "Several keys for one service" }), h("span", { class: "small", text: "A key that hits a limit rests and the next one takes over" })), h("select", { "aria-label": "Key rotation", onchange: e => act(() => api("/api/strategy", { strategy: e.target.value }), "Saved") }, ...S.strategies.map(s => h("option", { value: s, selected: s === S.strategy, text: s === "round_robin" ? "Spread the work" : "Use them in order" })))),
    h("div", { class: "opt" }, h("div", {}, h("b", { text: "Model" }), h("span", { class: "small", text: "Automatic ranks what each service offers and moves on if one fails" })), h("select", { "aria-label": "Model selection", onchange: e => act(() => api("/api/modelmode", { mode: e.target.value }), "Saved") }, h("option", { value: "manual", selected: S.model_mode !== "auto", text: "The one I choose" }), h("option", { value: "auto", selected: S.model_mode === "auto", text: "Automatic" }))),
    h("div", { class: "row" }, h("button", { text: "Refresh all model lists", onclick: async e => { const t = e.target; t.disabled = true; t.textContent = "Fetching lists"; try { const r = await api("/api/refresh_all", {}); for (const [p, m] of Object.entries(r.models || {})) modelCache[p] = m || []; toast("Model lists are up to date"); await refreshKeys(true, true, false); } catch (x) { toast(x.message, 6000); } finally { t.disabled = false; t.textContent = "Refresh all model lists"; } } }))));
  requestAnimationFrame(() => { pane.scrollTop = savedScroll; restoreInputs(savedInputs); });
}

function badge(txt, cls) { return h("span", { class: "badge " + (cls || ""), text: txt }); }
function fmtTime(s) { return s >= 3600 ? Math.round(s / 3600) + "h" : s >= 60 ? Math.round(s / 60) + "m" : s + "s"; }

function poolCard(p, idx, open) {
  const dl = h("datalist", { id: "dl-" + p.pool });
  (modelCache[p.pool] || []).forEach(m => dl.append(h("option", { value: m })));
  const mIn = h("input", { value: p.model, list: "dl-" + p.pool, placeholder: "model id", spellcheck: false, "data-persist": "model-" + p.pool });
  const note = h("span", { class: "small" });
  const loadModels = async refresh => {
    note.textContent = "loading model list…";
    try {
      const d = await api(`/api/models?pool=${encodeURIComponent(p.pool)}${refresh ? "&refresh=1" : ""}`);
      modelCache[p.pool] = d.models;
      dl.replaceChildren(...d.models.map(m => h("option", { value: m })));
      note.textContent = d.models.length
        ? d.models.length + " models available: click the box and type to filter" +
          (d.listed === false ? "  The current model is NOT in this list" : "")
        : (d.note || "this service has no model list: type the id");
      note.style.color = d.listed === false ? "var(--bad)" : "";
    } catch (e) { note.textContent = e.message; }
  };
  const applyModel = () => act(async () => await api("/api/pool/model", { pool: p.pool, model: mIn.value }),
    r => r.listed === false ? "Saved: but this model is not in the service's list, it may fail" : "Model set for all " + p.keys.length + " keys");
  entrable(mIn, applyModel);

  const autoBtn = h("button", { class: "auto-btn", title: "Probe candidates with a tiny real call and pick a working main + fallback for this pool", text: "Auto",
    onclick: async e => {
      const t = e.target; t.textContent = "Trying models"; t.disabled = true;
      try {
        const r = await api("/api/pool/auto", { pool: p.pool });
        if (!r.saved) { toast(r.note || "No model answered: check keys/models", 6000); }
        else {
          toast(`${p.pool}: main=${r.main}` + (r.fallback ? `, fallback=${r.fallback}` : " (no distinct fallback)"), 6000);
          mIn.value = r.main;
          if (r.fallback) fbIn.value = r.fallback;
          await refreshKeys(true, true, false);
        }
      } catch (err) { toast(err.message, 6000); }
      finally { t.textContent = "Auto"; t.disabled = false; }
    } });

  const fbIn = h("input", { value: p.fallbacks.join(", "), placeholder: "optional: other models to try, separated by commas", spellcheck: false, list: "dl-" + p.pool, "data-persist": "fb-" + p.pool });
  const saveFb = () => act(async () => {
    const r = await api("/api/pool/fallbacks", { pool: p.pool, models: fbIn.value });
    if (r.dropped && r.dropped.length)
      toast(`Ignored ${r.dropped.length} entr(ies) equal to the main model`, 5000);
    return r;
  }, "Fallback models saved");
  entrable(fbIn, saveFb);

  const c = p.counts;
  const keysList = h("details", { class: "kl", "data-pool": p.pool, open: open || undefined },
    h("summary", { class: "small", text: p.keys.length === 1 ? "1 key" : p.keys.length + " keys" }),
    h("div", { class: "keys" }, ...p.keys.map(k => {
      const used = fmtUsedAt(k.last_used_at);
      const infoText = k.status === "ready"
        ? `${used ? used + " · " : ""}ok ${k.ok} · fail ${k.fail}`
        : `${k.status === "auth" ? "INVALID KEY" : k.status} ${fmtTime(k.remaining)}${k.reason ? ": " + k.reason : ""}`;
      const infoTitle = [k.reason, k.last_error, "score=" + k.score, used].filter(Boolean).join(" · ");
      return h("div", { class: "kk" },
        h("span", { class: "dot " + k.status, title: k.status }),
        h("span", { class: "nm", text: k.name }),
        h("span", { class: "mk", text: k.masked }),
        h("span", { class: "info", title: infoTitle, text: infoText }),
        h("input", { value: k.model || "", list: "dl-" + p.pool, placeholder: "model id", spellcheck: false,
          "data-persist": "key-model-" + k.name,
          onchange: e => act(() => api("/api/key/model", { name: k.name, model: e.target.value }), "Model set for " + k.name) }),
        h("button", { text: "Refresh", title: "Refresh this key's model list",
          onclick: e => { e.target.textContent = "…"; act(() => api(`/api/key/models?name=${encodeURIComponent(k.name)}&refresh=1`), "Refreshed " + k.name).finally(() => e.target.textContent = "Refresh"); } }),
        h("button", { text: "test", title: "Send a real tiny request with this key",
          onclick: ev => { ev.target.textContent = "…"; act(async () => (await api("/api/keys/test", { name: k.name })).results[0],
            r => r.ok ? k.name + " works" : k.name + ": " + r.text.slice(0, 120)).finally(() => ev.target.textContent = "test"); } }),
        h("button", { class: "danger", text: "Remove", title: "Remove this key",
          onclick: async () => { if (await confirmDlg("Remove key?", "Remove " + k.name + " from the pool?", "Remove")) act(() => api("/api/keys/remove", { name: k.name }), "Removed"); } }));
    })));

  const addBox = h("textarea", { class: "keysbox", placeholder: "Paste more keys for this service: one per line or comma separated", spellcheck: false, "data-persist": "addkeys-" + p.pool });
  const addKeysBtn = h("button", { text: "Add keys to " + p.pool,
    onclick: () => addBox.value.trim() && act(async () => {
      const r = await api("/api/keys/add", { pool: p.pool, keys: addBox.value });
      addBox.value = ""; return r;
    }, r => `Added ${r.added} key(s)` + (r.duplicates ? `, ${r.duplicates} duplicate(s) skipped` : "")) });
  addBox.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); addKeysBtn.click(); } });

  return h("div", { class: "card" },
    h("h3", {},
      p.pool, idx === 0 ? badge("used first") : null,
      badge(c.ready + " ready", c.ready ? "g" : "r"),
      c.cooling ? badge(c.cooling + " cooling", "w") : null,
      c.invalid ? badge(c.invalid + " invalid", "r") : null,
      h("span", { style: "flex:1" }),
      h("button", { class: "ghost", title: "Higher priority", "aria-label": "Higher priority", text: "Up", disabled: idx === 0,
        onclick: () => act(() => { const n = S.pools.map(x => x.pool); [n[idx - 1], n[idx]] = [n[idx], n[idx - 1]]; return api("/api/pool/order", { names: n }); }, null) }),
      h("button", { class: "ghost", title: "Lower priority", "aria-label": "Lower priority", text: "Down", disabled: idx === S.pools.length - 1,
        onclick: () => act(() => { const n = S.pools.map(x => x.pool); [n[idx + 1], n[idx]] = [n[idx], n[idx + 1]]; return api("/api/pool/order", { names: n }); }, null) })),
    h("div", { class: "small", text: p.base_url }),
    h("div", { class: "row" },
      h("b", { text: "Model", style: "width:70px" }), mIn, autoBtn,
      h("button", { class: "primary", text: "Apply", onclick: applyModel }),
      h("button", { text: "List…", title: "Load the models this service offers", onclick: () => loadModels(true) })),
    dl, h("div", { class: "row" }, note),
    h("div", { class: "row" }, h("b", { text: "Fallback", style: "width:70px" }), fbIn,
      h("button", { text: "Save", title: "Tried (on every key) when the chosen model is out of quota: quotas are per model", onclick: saveFb })),
    h("div", { class: "row" },
      h("button", { text: "Test one", onclick: e => { e.target.textContent = "Testing"; act(async () => (await api("/api/keys/test", { name: p.keys[0].name })).results, rs => rs[0].ok ? "Works: " + p.keys[0].name : "Failed: " + rs[0].text.slice(0, 140)).finally(() => e.target.textContent = "Test one"); } }),
      p.keys.length > 1 ? h("button", { text: "Test all " + p.keys.length,
        onclick: e => { e.target.textContent = "Testing"; act(async () => (await api("/api/keys/test", { pool: p.pool })).results, rs => rs.filter(r => r.ok).length + "/" + rs.length + " keys work").finally(() => e.target.textContent = "Test all " + p.keys.length); } }) : null,
      h("button", { text: "Reset cooldowns", onclick: () => act(() => api("/api/keys/revive", { pool: p.pool }), "Cooldowns cleared") }),
      h("button", { class: "danger", text: "Remove service",
        onclick: async () => { if (await confirmDlg("Remove service?", "Remove " + p.pool + " and all its " + p.keys.length + " keys?", "Remove service")) act(() => api("/api/pool/remove", { pool: p.pool }), "Removed"); } })),
    keysList,
    h("div", { class: "row" }, addBox),
    h("div", { class: "row" }, addKeysBtn));
}

function addServiceCard() {
  const P = n => h("input", { spellcheck: false, ...n }), name = P({ placeholder: "groq", "data-persist": "add-svc-name" }), url = P({ placeholder: "https://example.com/v1", "data-persist": "add-svc-url" }), model = P({ placeholder: "leave empty to pick one automatically", "data-persist": "add-svc-model" });
  const keys = h("textarea", { class: "keysbox", placeholder: "Paste one key, or several on separate lines", spellcheck: false, "data-persist": "add-svc-keys" }), found = h("div", { class: "small", text: "Gemini, Groq, OpenRouter, OpenAI, Anthropic and DeepSeek keys are recognised by their format." });
  const preset = h("select", { "aria-label": "Service", onchange: () => { const p = S.presets.find(x => x.name === preset.value); name.value = p ? p.name : ""; url.value = p ? p.base_url : ""; model.value = p ? p.model : ""; if (!p) more.open = true; } }, h("option", { value: "", text: "Recognise the service from the key" }), ...S.presets.map(p => h("option", { value: p.name, text: p.name })), h("option", { value: "?", text: "Another OpenAI-compatible service" }));
  let tm; keys.addEventListener("input", () => { clearTimeout(tm); tm = setTimeout(async () => { const k = keys.value.trim().split(/[\s,]+/)[0]; if (!k || name.value) return; try { const d = await api("/api/detect", { key: k }); found.textContent = d.provider ? "This is a " + d.provider + " key." : "This key's format is not known. Choose the service above."; } catch (_) {} }, 250); });
  const add = h("button", { class: "primary", text: "Add key", onclick: () => act(async () => {
    if (!keys.value.trim() && /localhost|127\.0\.0\.1/.test(url.value)) keys.value = "local";
    const r = await api("/api/keys/add", { pool: name.value, base_url: url.value, model: model.value, keys: keys.value }); [name, url, model, keys].forEach(e => e.value = ""); setTimeout(() => refreshKeys(true, true, false), 2500); return r;
  }, r => (r.added === 1 ? "Key added" : r.added + " keys added") + (r.duplicates ? `, ${r.duplicates} already there` : "")) });
  const more = h("details", { style: "margin:10px 0" }, h("summary", { class: "small", text: "Address and model" }), h("div", { class: "mcp-form" }, h("label", { text: "Name" }), name, h("label", { text: "Base address (OpenAI-compatible)" }), url, h("label", { text: "Model" }), model));
  return h("div", { class: "card" }, h("h3", { text: S.pools.length ? "Add another service" : "Add your first key" }),
    h("div", { class: "small" }, "Free keys: ", h("a", { href: "https://aistudio.google.com/apikey", target: "_blank", rel: "noopener", text: "Google Gemini" }), " (sees images) and ", h("a", { href: "https://console.groq.com/keys", target: "_blank", rel: "noopener", text: "Groq" }), " (fast, and the best voice typing). Ollama and LM Studio need no key."),
    h("div", { class: "row" }, preset), keys, found, more, h("div", { class: "row" }, add), h("div", { class: "small", text: "Keys stay on this computer in data/providers.json and are never sent to the browser." }));
}

/* MCP */
function parseEnvLines(text) {
  const out = {};
  for (const raw of (text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const i = line.indexOf("=");
    if (i <= 0) continue;
    const k = line.slice(0, i).trim();
    let v = line.slice(i + 1).trim();
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1, -1);
    if (k) out[k] = v;
  }
  return out;
}
function dumpEnv(obj) {
  return Object.entries(obj || {}).map(([k, v]) => `${k}=${v}`).join("\n");
}
function parseHeaderLines(text) {
  const out = {};
  for (const raw of (text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const i = line.indexOf(":");
    if (i <= 0) continue;
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return out;
}
function dumpHeaders(obj) {
  return Object.entries(obj || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
}
function looksSecret(key) {
  const k = (key || "").toLowerCase();
  return /(token|key|secret|password|passwd|auth|credential|api|pat)/.test(k);
}

function mcpServerCard(m) {
  const dl = h("details", { class: "mcp-card" },
    h("summary", { style: "list-style:none;cursor:pointer" },
      h("div", { class: "mcp-hd" },
        badge(m.ready ? "connected" : "stopped", m.ready ? "g" : ""),
        h("span", { class: "nm", text: m.name }),
        badge(m.tools + " tools", m.tools ? "g" : ""),
        m.transport === "http" ? badge("http", "i") : badge("stdio", "w"),
        h("span", { style: "flex:1" }),
        h("button", { class: "ghost", text: "Edit",
          onclick: e => { e.stopPropagation(); toggleEdit(); } }))),
    h("div", { class: "mcp-meta", text: m.command || m.url || "" }),
    m.error ? h("div", { class: "note err", text: m.error }) : null,
    m.tool_names && m.tool_names.length
      ? h("div", { class: "mcp-meta", text: "Tools: " + m.tool_names.slice(0, 12).join(", ") + (m.tool_names.length > 12 ? "…" : "") })
      : null,
    h("div", { class: "mcp-actions" },
      h("button", { text: m.ready ? "Stop" : "Start",
        onclick: () => act(() => m.ready ? api("/api/mcp/stop", { name: m.name }) : api("/api/mcp/start", { name: m.name }),
                           m.ready ? "Stopped" : r => `${m.name}: ${r.tools} tools`) }),
      h("button", { text: "Restart", disabled: !m.ready,
        onclick: () => act(() => api("/api/mcp/restart", { name: m.name }), r => `${m.name}: ${r.tools} tools`) }),
      h("button", { class: "danger", text: "Delete",
        onclick: async () => {
          if (!(await confirmDlg("Delete MCP server?",
              "This removes '" + m.name + "' from data/mcp.json and stops its process.",
              "Delete"))) return;
          act(() => api("/api/mcp/delete", { name: m.name }), "Deleted " + m.name);
        } })),
    h("div", { class: "mcp-edit", hidden: true }, mcpEditor(m)));

  function toggleEdit() {
    const box = dl.querySelector(".mcp-edit");
    if (!box) return;
    box.hidden = !box.hidden;
    if (!box.hidden) box.querySelector("input")?.focus();
  }
  return dl;
}

function mcpEditor(m) {
  const name = h("input", { value: m.name, placeholder: "server name", spellcheck: false });
  const cmd = h("input", { value: m.command || "", placeholder: "command (e.g. npx): leave blank for remote", spellcheck: false });
  const args = h("input", { value: (m.args || []).join(" "), placeholder: "args, space-separated", spellcheck: false });
  const url = h("input", { value: m.url || "", placeholder: "remote URL (leave blank for local)", spellcheck: false });
  const prefilledEnv = (m.env_keys || []).map(k => `${k}=${looksSecret(k) ? "***" : ""}`).join("\n");
  const envIn = h("textarea", {
    class: "keysbox", spellcheck: false,
    placeholder: "ENV vars, one KEY=VALUE per line. Use *** to keep an existing secret.",
  });
  envIn.value = prefilledEnv;
  const prefilledHeaders = (m.header_keys || []).map(k => `${k}: ***`).join("\n");
  const headersIn = h("textarea", {
    class: "keysbox", spellcheck: false,
    placeholder: "HTTP headers (remote only), one Header: value per line. Use *** to keep an existing secret.",
  });
  headersIn.value = prefilledHeaders;
  const save = h("button", { class: "primary", text: "Save & restart",
    onclick: () => act(() => api("/api/mcp/update", {
      old_name: m.name,
      name: name.value.trim(),
      command: cmd.value.trim(),
      args: args.value.split(/\s+/).filter(Boolean),
      url: url.value.trim(),
      env: parseEnvLines(envIn.value),
      headers: parseHeaderLines(headersIn.value),
      masked_secrets: true,
    }), r => `Saved ${r.name}: ${r.tools} tools`) });
  return h("div", { class: "mcp-form" },
    h("label", { text: "Name" }), name,
    h("label", { text: "Command (local stdio)" }), cmd,
    h("label", { text: "Args" }), args,
    h("label", { text: "URL (remote Streamable HTTP)" }), url,
    h("label", { text: "Environment variables" }), envIn,
    h("label", { text: "HTTP headers" }), headersIn,
    h("div", { class: "mcp-actions" },
      h("button", { text: "Cancel", onclick: e => { e.target.closest("details").querySelector(".mcp-edit").hidden = true; } }),
      save));
}

function mcpAddCard() {
  const name = h("input", { placeholder: "server name (e.g. filesystem)", spellcheck: false });
  const cmd = h("input", { placeholder: "command (e.g. npx)", spellcheck: false });
  const args = h("input", { placeholder: "args, space-separated", spellcheck: false });
  const url = h("input", { placeholder: "remote URL (leave blank for local)", spellcheck: false });
  const envIn = h("textarea", { class: "keysbox", spellcheck: false, placeholder: "ENV vars, one KEY=VALUE per line" });
  const headersIn = h("textarea", { class: "keysbox", spellcheck: false, placeholder: "HTTP headers (remote only), one Header: value per line" });
  const addBtn = h("button", { class: "primary", text: "Add & connect",
    onclick: () => act(async () => {
      const r = await api("/api/mcp/add", {
        name: name.value.trim(), command: cmd.value.trim(),
        args: args.value.split(/\s+/).filter(Boolean),
        url: url.value.trim(),
        env: parseEnvLines(envIn.value), headers: parseHeaderLines(headersIn.value),
      });
      [name, cmd, args, url, envIn, headersIn].forEach(el => el.value = ""); return r;
    }, r => `Connected ${r.name}: ${r.tools} tools`) });
  [name, cmd, args, url].forEach(el => entrable(el, () => addBtn.click()));
  return h("div", { class: "card", id: "mcp-add" },
    h("h3", { text: "Add an MCP server" }),
    h("div", { class: "mcp-form" },
      h("label", { text: "Name" }), name,
      h("label", { text: "Command (local stdio)" }), cmd,
      h("label", { text: "Args" }), args,
      h("label", { text: "URL (remote Streamable HTTP)" }), url,
      h("label", { text: "Environment variables" }), envIn,
      h("label", { text: "HTTP headers" }), headersIn),
    h("div", { class: "mcp-actions" }, addBtn),
    h("div", { class: "small", text: "Local server: fill command + args. Remote server: fill the URL. Tokens go in the env or headers box. Pick a server from the registry below to autofill." }));
}

async function renderMcp() {
  return withFocus(() => _renderMcpInner());
}
async function _renderMcpInner() {
  const pane = $("#pane-mcp"); if (!pane || !S) return;
  const scroll = pane.scrollTop;
  pane.replaceChildren();

  pane.append(h("div", { class: "card" }, h("div", { class: "small", text: "Connectors give Omni new tools through MCP servers. Add one below by hand or from the public registry." })));

  if (S.mcp_load_errors && S.mcp_load_errors.length) {
    pane.append(h("div", { class: "note err", text: S.mcp_load_errors.join("\n") }));
  }

  if (S.mcp && S.mcp.length) {
    for (const m of S.mcp) pane.append(mcpServerCard(m));
  } else {
    pane.append(h("div", { class: "card" }, h("div", { class: "small", text: "No servers configured yet." })));
  }

  pane.append(mcpAddCard());

  const searchIn = h("input", { placeholder: "Search the registry (filesystem, github, sqlite, youtube…)", spellcheck: false });
  const refreshBtn = h("button", { text: "Refresh catalog", title: "Re-fetch the official MCP registry (cached for 1h)",
    onclick: () => loadRegistry(true) });
  const results = h("div", { class: "mcp-reg" });
  const hint = h("div", { class: "small", style: "margin-top:6px" });

  let cache = null;

  function applyTemplate(row) {
    const t = row.template;
    if (!t || t.unsupported) {
      hint.textContent = (t && t.reason) || "This registry entry has no usable template: fill it in manually.";
      return;
    }
    const card = $("#mcp-add");
    if (!card) return;
    const [nameI, cmdI, argsI, urlI, envI, hdrI] = card.querySelectorAll(".mcp-form input, .mcp-form textarea");
    const short = (row.name || "").split("/").pop().replace(/[^A-Za-z0-9_\-]/g, "_").slice(0, 32) || "mcp";
    if (nameI) nameI.value = short;
    if (t.transport === "http") {
      if (urlI) urlI.value = t.url || "";
      if (cmdI) cmdI.value = "";
      if (argsI) argsI.value = "";
      hint.textContent = "Autofilled remote endpoint for " + row.name + (t.note ? " (" + t.note + ")" : "") + ". Review, then click Add & connect.";
    } else {
      if (urlI) urlI.value = "";
      if (cmdI) cmdI.value = t.command || "";
      if (argsI) argsI.value = (t.args || []).join(" ");
      if (envI) envI.value = dumpEnv(t.env || {});
      hint.textContent = "Autofilled local command for " + row.name +
        (row.env_required && row.env_required.length ? " : fill the required env vars before connecting." : "") + " Review, then click Add & connect.";
    }
    if (hdrI) hdrI.value = "";
    card.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function renderResults() {
    const q = (searchIn.value || "").toLowerCase();
    const rows = (cache || []).filter(r =>
      !q || r.name.toLowerCase().includes(q) || r.title.toLowerCase().includes(q) ||
      (r.description || "").toLowerCase().includes(q) ||
      (r.categories || []).some(c => c.toLowerCase().includes(q)));
    if (!rows.length) { results.replaceChildren(h("div", { class: "small", style: "padding:10px", text: "No matching servers." })); return; }
    results.replaceChildren(...rows.slice(0, 150).map(r => {
      const disabled = r.template && r.template.unsupported;
      return h("div", { class: "mcp-row", title: r.description || r.name,
        style: disabled ? "opacity:.55;cursor:not-allowed" : "",
        onclick: disabled ? null : () => applyTemplate(r) },
        h("div", { class: "body" },
          h("div", { class: "t" }, r.title || r.name),
          h("div", { class: "small", text: r.name }),
          r.description ? h("div", { class: "d", text: r.description }) : null,
          h("div", { class: "tags" },
            r.installed ? badge("installed", "g") : null,
            r.runtime ? badge(r.runtime, "i") : null,
            ...(r.env_required || []).slice(0, 4).map(e => badge(e.name + " *", "w")),
            ...(r.categories || []).slice(0, 4).map(c => badge(c)))));
    }));
  }

  async function loadRegistry(force) {
    results.replaceChildren(h("div", { class: "small", style: "padding:10px", text: "Loading registry…" }));
    try {
      const d = await api(`/api/mcp_registry?limit=400${force ? "&refresh=1" : ""}`);
      cache = d.servers || [];
      if (d.error) hint.textContent = "Registry unavailable: " + d.error + ": you can still add a server by hand above.";
      renderResults();
    } catch (e) {
      results.replaceChildren(h("div", { class: "note err", text: e.message }));
    }
  }
  searchIn.addEventListener("input", renderResults);
  entrable(searchIn, () => results.querySelector(".mcp-row:not([style*='not-allowed'])")?.click());

  pane.append(h("div", { class: "card" },
    h("h3", { text: "Browse the official registry" }),
    h("div", { class: "small", text: "Every server below is fetched live from registry.modelcontextprotocol.io. Required env vars are badged with *." }),
    h("div", { class: "row" }, searchIn, refreshBtn),
    results,
    hint));

  loadRegistry(false);
  pane.scrollTop = scroll;
}

async function loadMemory() {
  return withFocus(_loadMemoryInner);
}
async function _loadMemoryInner() {
  const pane = $("#pane-memory");
  if (!pane) return;
  pane.replaceChildren(h("div", { class: "small", style: "padding:10px", text: "Loading memory…" }));
  let d;
  try { d = await api("/api/memory/list"); }
  catch (e) { pane.textContent = e.message; return; }

  const factsCard = h("div", { class: "card" },
    h("h3", { text: "Known facts" }),
    d.facts.length
      ? h("div", { class: "listf" }, ...d.facts.map(f =>
          h("div", { class: "fi" },
            h("span", { text: f.key + ": " + f.value }),
            h("button", { class: "danger", text: "Remove", title: "Delete fact",
              onclick: async () => {
                if (!(await confirmDlg("Delete fact?", "Remove '" + f.key + "'?", "Delete"))) return;
                try { await api("/api/memory/delete", { query: f.key, kind: "fact" }); loadMemory(); }
                catch (e) { toast(e.message); }
              } }))))
      : h("div", { class: "small", text: "No facts stored yet." }));

  const memCard = h("div", { class: "card" },
    h("h3", { text: "Memories (" + d.memories.length + ")" }),
    d.memories.length
      ? h("div", { class: "listf", style: "max-height:400px;overflow:auto" }, ...d.memories.map(m =>
          h("div", { class: "fi" },
            h("span", { title: m.content, text: "[" + m.timestamp + "] " + m.content.slice(0, 120) }),
            h("button", { class: "danger", text: "Remove", title: "Delete memory",
              onclick: async () => {
                if (!(await confirmDlg("Delete memory?", "Remove this memory entry?", "Delete"))) return;
                try { await api("/api/memory/delete", { query: m.content }); loadMemory(); }
                catch (e) { toast(e.message); }
              } }))))
      : h("div", { class: "small", text: "No memories stored yet." }));

  const dangerCard = h("div", { class: "card" },
    h("h3", { text: "Start over" }),
    h("div", { class: "small", text: "Wipes every memory and fact, and deletes the LanceDB vector store. This cannot be undone." }),
    h("div", { class: "row", style: "margin-top:10px" },
      h("button", { class: "danger", text: "Clear all memory",
        onclick: async () => {
          if (!(await confirmDlg("Clear ALL memory?",
            "This deletes every saved memory, every fact, and the vector database. There is no undo.",
            "Clear everything"))) return;
          try { const r = await api("/api/memory/clear", { confirm: true }); toast(r.message || "Memory cleared"); loadMemory(); }
          catch (e) { toast(e.message, 6000); }
        } })));

  pane.replaceChildren(
    h("div", { class: "card" },
      h("div", { class: "small", text: "What Omni remembers from one chat to the next." })),
    factsCard, memCard, dangerCard);
}


/* ---------- Schedules ---------- */
function fmtWhen(ts) {
  if (!ts) return "never";
  const d = ts - Date.now() / 1000;
  const a = Math.abs(d), u = a < 90 ? [Math.round(a), "s"] : a < 5400 ? [Math.round(a / 60), "m"] : a < 172800 ? [Math.round(a / 3600), "h"] : [Math.round(a / 86400), "d"];
  return d >= 0 ? `in ${u[0]}${u[1]}` : `${u[0]}${u[1]} ago`;
}
async function loadSchedules() {
  const pane = $("#pane-schedules");
  pane.replaceChildren(h("div", { class: "skel" }), h("div", { class: "skel", style: "width:70%" }));
  let d;
  try { d = await api("/api/schedules"); } catch (e) { pane.textContent = e.message; return; }
  const run = async (fn, ok) => { try { await fn(); if (ok) toast(ok); loadSchedules(); } catch (e) { toast(e.message, 5000); } };
  const nm = h("input", { placeholder: "Name, e.g. morning standup" });
  const pr = h("textarea", { class: "keysbox", style: "height:70px", placeholder: "What should Omni do? The job starts with no chat history, so be specific." });
  const cr = h("input", { placeholder: "0 9 * * mon-fri   (minute hour day month weekday)", spellcheck: false, style: "font-family:var(--font-mono)" });
  const presets = [["Every hour", "0 * * * *"], ["Daily 9:00", "0 9 * * *"], ["Weekdays 9:00", "0 9 * * mon-fri"], ["Mondays 8:00", "0 8 * * mon"]];
  const jobs = (d.jobs || []).map(j => h("div", { class: "card" },
    h("h4", {}, j.name, h("span", { class: "badge " + ((j.last_status || "ok").startsWith("error") ? "r" : "g"), text: j.last_status || "not run yet" })),
    h("div", { class: "small", text: (j.cron ? "cron " + j.cron : j.once ? "one-off" : "every " + j.every + "s") + " · next " + fmtWhen(j.next_at) + " · ran " + (j.runs || 0) + "×" }),
    h("div", { class: "small", style: "margin-top:6px;white-space:pre-wrap", text: (j.prompt || "").slice(0, 200) }),
    j.last_output ? h("details", { style: "margin-top:8px" }, h("summary", { class: "small", style: "cursor:pointer", text: "Last result" }),
      h("div", { style: "margin-top:6px;font-size:13px" }, md(j.last_output))) : null,
    h("div", { class: "row" }, h("button", { class: "danger", text: "Cancel job", onclick: () => run(() => api("/api/schedules/cancel", { id: j.id }), "Job cancelled") }))));
  pane.replaceChildren(
    h("div", { class: "card" }, h("h3", { text: "New scheduled task" }), nm, pr,
      h("div", { class: "row" }, ...presets.map(([l, c]) => h("button", { class: "ghost", text: l, onclick: () => { cr.value = c; } }))),
      cr,
      h("div", { class: "small", text: "Times are in this computer's time zone. Jobs run while Omni is running." }),
      h("div", { class: "row" }, h("button", { class: "primary", text: "Schedule", onclick: () => run(() => api("/api/schedules/add", { name: nm.value || "job", prompt: pr.value, cron: cr.value }), "Scheduled") }))),
    jobs.length ? h("div", {}, ...jobs) : h("div", { class: "small", text: "No scheduled tasks yet." }));
}

/* ---------- Insights: what Omni has learned ---------- */
const EV_LABEL = { skill_created: "New skill", skill_improved: "Skill improved", memory: "Remembered", lesson: "Lesson", correction: "Correction" };
async function loadInsights() {
  const pane = $("#pane-insights");
  pane.replaceChildren(h("div", { class: "skel" }), h("div", { class: "skel", style: "width:60%" }));
  let d;
  try { d = await api("/api/insights"); } catch (e) { pane.textContent = e.message; return; }
  const t = d.usage.totals || {};
  const days = (d.usage.days || []).slice(-14);
  const peak = Math.max(1, ...days.map(x => x.req || 0));
  const reflectBox = h("input", { type: "checkbox", checked: d.reflect, onchange: async (e) => {
    try { await api("/api/insights/reflect", { on: e.target.checked }); toast(e.target.checked ? "Learning is on" : "Learning is off"); } catch (x) { toast(x.message); } } });
  pane.replaceChildren(
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("b", { text: d.skills_total }), h("span", { text: "skills (" + d.skills_auto + " learned by Omni)" })),
      h("div", { class: "stat" }, h("b", { text: d.facts }), h("span", { text: "facts about you" })),
      h("div", { class: "stat" }, h("b", { text: d.notes }), h("span", { text: "memory notes" })),
      h("div", { class: "stat" }, h("b", { text: (t.req || 0) }), h("span", { text: "model calls (" + (t.fail || 0) + " failed)" }))),
    h("div", { class: "card" },
      h("h4", { text: "Learning loop" }),
      h("label", { class: "small", style: "display:flex;gap:8px;align-items:center;cursor:pointer" }, reflectBox,
        "After hard tasks, reflect and keep what is worth keeping (skills, preferences, lessons)."),
      h("div", { class: "bars", title: "Model calls per day" }, ...days.map(x => h("i", { style: "height:" + Math.max(4, Math.round((x.req || 0) / peak * 100)) + "%", title: x.day + ": " + (x.req || 0) })))),
    h("div", { class: "card" }, h("h4", { text: "Recent learning" }),
      d.events.length ? h("ul", { class: "feed" }, ...d.events.map(e => h("li", {},
        h("span", { class: "when", text: fmtWhen(e.t) }),
        h("span", {}, h("b", { text: (EV_LABEL[e.kind] || e.kind) + ": " }), e.text))))
        : h("div", { class: "small", text: "Nothing yet. After a multi-step task Omni reviews what happened and saves reusable skills and lessons here." })),
    h("div", { class: "card" }, h("h4", { text: "Skills" }),
      d.skills.length ? h("ul", { class: "feed" }, ...d.skills.map(k => h("li", {},
        h("span", { class: "when", text: "×" + k.uses }),
        h("span", { style: "flex:1;min-width:0" }, h("b", { text: k.name }), " ", h("span", { class: "badge " + (k.source === "auto" ? "i" : ""), text: k.source }),
          h("div", { class: "small", text: k.description }))))) 
        : h("div", { class: "small", text: "No skills yet. Ask Omni to save one, or let it learn from your tasks." })));
}

/* ---------- Gateway (OmniRoute-style proxy) + usage ---------- */
async function loadGateway() {
  const pane = $("#pane-gateway");
  if (!pane) return;
  let g, u;
  try { [g, u] = await Promise.all([api("/api/gateway"), api("/api/usage")]); }
  catch (e) { pane.textContent = e.message; return; }
  const run = async (fn, ok) => { try { await fn(); if (ok) toast(ok); loadGateway(); } catch (e) { toast(e.message, 5000); } };
  const kids = [];
  const base = g.url;
  const copy = t => copyText(t);
  kids.push(h("div", { class: "card" },
    h("h4", { text: g.running ? "Gateway is running" : "Gateway is stopped" }),
    h("div", { class: "small", text: "Point any OpenAI- or Anthropic-compatible tool (Cursor, Claude Code, Cline, SDKs) here. Omni rotates keys and fails over for you." }),
    h("div", { class: "row", style: "margin-top:8px" },
      h("code", { text: base }),
      h("button", { text: "Copy", onclick: () => copy(base) })),
    h("div", { class: "small", style: "margin-top:6px", text: "Model name: auto  ·  pool  ·  pool/model  ·  or a combo below. Anthropic clients: base URL " + base.replace(/\/v1$/, "") + " (endpoint /v1/messages)." })));
  const t = u.totals || {};
  kids.push(h("div", { class: "card" },
    h("h4", { text: "Usage" }),
    h("div", { class: "small", text: `${t.req || 0} requests · ${t.ok || 0} ok · ${t.fail || 0} failed · ${(t.prompt_tokens || 0) + (t.completion_tokens || 0)} tokens` }),
    ...(u.rows || []).slice(0, 12).map(r => h("div", { class: "small", style: "margin-top:4px",
      text: `${r.pool}/${r.model}: ${r.req} req, ${r.fail || 0} fail, ${r.avg_ms || 0} ms` })),
    h("div", { class: "row", style: "margin-top:8px" },
      h("button", { text: "Reset", onclick: () => run(() => api("/api/usage/reset", {}), "Usage reset") }))));
  const poolList = (g.pools || []).map(p => `${p.pool}/${p.model}`).join(", ") || "(add keys first)";
  const cn = h("input", { placeholder: "combo name, e.g. coding", spellcheck: false });
  const ct = h("input", { placeholder: "targets: pool/model, pool/model …", spellcheck: false });
  const cs = h("select", {}, ...(g.strategies || []).map(x => h("option", { value: x, text: x })));
  kids.push(h("div", { class: "card" },
    h("h4", { text: "Combos" }),
    h("div", { class: "small", text: "Ordered fallbacks under one model name. Available: " + poolList }),
    ...Object.entries(g.combos || {}).map(([n, c]) => h("div", { class: "row", style: "margin-top:6px" },
      h("code", { text: n }), h("span", { class: "small", text: `${c.strategy}: ${c.targets.join(" → ")}` }),
      h("button", { class: "danger", text: "Remove", onclick: () => run(() => api("/api/gateway/combo_delete", { name: n }), "Removed") }))),
    h("div", { class: "row", style: "margin-top:8px" }, cn, ct, cs,
      h("button", { class: "primary", text: "Add", onclick: () => run(() => api("/api/gateway/combo", { name: cn.value, targets: ct.value, strategy: cs.value }), "Combo saved") }))));
  const kn = h("input", { placeholder: "key name, e.g. cursor", spellcheck: false });
  kids.push(h("div", { class: "card" },
    h("h4", { text: "Gateway API keys" }),
    h("div", { class: "small", text: g.keys.length ? "Requests must carry one of these keys." : "No keys: anyone on this computer can use the gateway. Create one to require authentication." }),
    ...g.keys.map(k => h("div", { class: "row", style: "margin-top:6px" },
      h("code", { text: k.prefix + "…" }), h("span", { class: "small", text: k.name }),
      h("button", { class: "danger", text: "Revoke", onclick: () => run(() => api("/api/gateway/key_delete", { id: k.id }), "Revoked") }))),
    h("div", { class: "row", style: "margin-top:8px" }, kn,
      h("button", { class: "primary", text: "Create key", onclick: async () => {
        try { const r = await api("/api/gateway/key_create", { name: kn.value || "key" });
          await promptDlg("Copy this key now", "It is not shown again.", r.key); loadGateway();
        } catch (e) { toast(e.message, 5000); } } }))));
  pane.replaceChildren(...kids);
}

async function loadSkills() {
  return withFocus(_loadSkillsInner);
}
async function _loadSkillsInner() {
  const pane = $("#pane-skills");
  if (!pane) return;
  pane.replaceChildren(h("div", { class: "small", style: "padding:10px", text: "Loading skills…" }));
  let d;
  try { d = await api("/api/skills"); }
  catch (e) { pane.textContent = e.message; return; }

  const nameIn = h("input", { placeholder: "skill_name (letters, digits, _, ., -)", spellcheck: false });
  const titleIn = h("input", { placeholder: "Title (optional, defaults to name)", spellcheck: false });
  const bodyIn = h("textarea", { class: "keysbox", spellcheck: false,
    placeholder: "Imperative steps the model should follow. E.g.\n1. Read main.py and utils.py\n2. Run pytest\n3. Write REVIEW.md with file:line refs",
    style: "min-height:120px" });
  const createBtn = h("button", { class: "primary", text: "Save skill",
    onclick: () => act(async () => {
      const r = await api("/api/skills/save", {
        name: nameIn.value.trim(), title: titleIn.value.trim(), body: bodyIn.value
      });
      nameIn.value = ""; titleIn.value = ""; bodyIn.value = "";
      return r;
    }, r => r.created ? `Created ${r.name}` : `Updated ${r.name}`) });
  const newCard = h("div", { class: "card card-hero" },
    h("h3", { text: "New or edited skill" }),
    h("div", { class: "small", text: "A skill is a reusable recipe the model can load before improvising. Saved as data/skills/<name>.md." }),
    h("div", { class: "row" }, nameIn, titleIn),
    bodyIn,
    h("div", { class: "row" }, createBtn));

  const listCard = h("div", { class: "card" },
    h("h3", { text: "Skills (" + d.skills.length + ")" }),
    d.skills.length
      ? h("div", { class: "listf" }, ...d.skills.map(s =>
          h("div", { class: "fi" },
            h("span", { title: s.title, text: s.name + ": " + s.title }),
            h("span", { class: "small", text: s.summary || "" }),
            h("button", { text: "Open", onclick: async () => {
              try { const k = await api("/api/skills/read?name=" + encodeURIComponent(s.name)); nameIn.value = k.name; titleIn.value = k.title || ""; bodyIn.value = k.body || ""; pane.scrollTop = 0; bodyIn.focus(); } catch (e) { toast(e.message); }
            } }),
            h("button", { class: "danger", text: "Remove", title: "Delete skill",
              onclick: async () => {
                if (!(await confirmDlg("Delete skill?", "Remove '" + s.name + "' permanently?", "Delete"))) return;
                try { await api("/api/skills/delete", { name: s.name }); loadSkills(); }
                catch (e) { toast(e.message); }
              } }))))
      : h("div", { class: "small", text: "No skills yet. Create one above: the model will see it next turn." }));

  pane.replaceChildren(newCard, listCard);
}

let browseKeyHandler = null;
function openBrowser(startPath, cb) {
  document.getElementById("browse")?.remove();
  const overlay = h("div", { id: "browse", class: "on" });
  const crumbs = h("div", { class: "crumbs" });
  const recent = h("div", { class: "recent" });
  const listing = h("div", { class: "listing", tabindex: "0" });
  const filterIn = h("input", { placeholder: "Filter…", style: "flex:1" });
  const deepBox = h("input", { type: "checkbox" });
  const hiddenBox = h("input", { type: "checkbox" });
  hiddenBox.checked = store.get("omni_ws_hidden") === "1";
  hiddenBox.addEventListener("change", () => { store.set("omni_ws_hidden", hiddenBox.checked ? "1" : "0"); go(curPath); });
  const drivesBox = h("div", { class: "row" });
  let allEntries = [], curPath = "", selIndex = -1;
  const history = [];

  const pathIn = h("input", { spellcheck: false, style: "flex:2;font-family:var(--font-mono);font-size:12.5px", "aria-label": "Current path" });
  pathIn.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); go(pathIn.value.trim() || curPath); } });

  function renderEntries() {
    const f = filterIn.value.toLowerCase();
    const filtered = f && !deepBox.checked ? allEntries.filter(en => en.name.toLowerCase().includes(f)) : allEntries;
    listing.replaceChildren(...filtered.slice(0, 500).map((en, i) => {
      const row = h("div", { class: "f", title: en.path, tabindex: "0", "data-idx": i },
        h("span", { style: "display:flex" }, ico(en.dir ? "folder" : "file")),
        h("span", { class: "nm", text: en.name }),
        en.dir ? null : h("span", { class: "small", text: Math.max(1, Math.round(en.size / 1024)) + " KB" }));
      row.addEventListener("click", () => {
        listing.querySelectorAll(".f.sel").forEach(x => x.classList.remove("sel"));
        row.classList.add("sel"); selIndex = i;
      });
      row.addEventListener("dblclick", () => { if (en.dir) go(en.path); });
      row.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); if (en.dir) go(en.path); } });
      return row;
    }));
    selIndex = -1;
  }
  listing.addEventListener("keydown", e => {
    const rows = [...listing.querySelectorAll(".f")]; if (!rows.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); selIndex = Math.min(rows.length - 1, selIndex + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); selIndex = Math.max(0, selIndex - 1); }
    else if (e.key === "Enter" && selIndex >= 0) { e.preventDefault(); rows[selIndex].dispatchEvent(new MouseEvent("dblclick")); return; }
    else return;
    rows.forEach((r, i) => r.classList.toggle("sel", i === selIndex));
    rows[selIndex].scrollIntoView({ block: "nearest" });
  });
  filterIn.addEventListener("input", () => { if (!deepBox.checked) renderEntries(); });
  deepBox.addEventListener("change", () => { if (deepBox.checked) go(curPath, true); });

  function setCrumbs(p) {
    crumbs.replaceChildren();
    const isWin = /^[A-Za-z]:[\\/]/.test(p);
    const parts = p.split(/[\\/]/).filter(Boolean);
    let acc = isWin ? "" : "/";
    crumbs.append(h("button", { class: "ghost", text: "Home", title: "Home",
      onclick: () => go((S && S.home) || "") }));
    parts.forEach((part, i) => {
      if (i === 0 && isWin) acc = part + "\\";
      else if (isWin) acc = acc.replace(/\\?$/, "\\") + part;
      else acc = acc.replace(/\/?$/, "/") + part;
      const target = acc, isLast = i === parts.length - 1;
      crumbs.append(h("span", { text: isWin ? "\\" : "/" }));
      crumbs.append(h("button", { class: "ghost crumb" + (isLast ? " cur" : ""), text: part, title: target, onclick: () => go(target) }));
    });
  }
  function renderRecent() {
    let rec = []; try { rec = JSON.parse(store.get("omni_recent_ws") || "[]"); } catch (_) { rec = []; }
    recent.replaceChildren(...[
      rec.length ? h("span", { class: "small", text: "Recent:" }) : null,
      ...rec.slice(0, 6).map(r => h("button", { class: "ghost", title: r, text: r.split(/[\\/]/).filter(Boolean).pop() || r, onclick: () => go(r) })),
      rec.length ? h("button", { class: "ghost small", text: "clear", onclick: () => { store.set("omni_recent_ws", "[]"); renderRecent(); } }) : null].filter(Boolean));
  }
  function pushRecent(p) {
    let rec = []; try { rec = JSON.parse(store.get("omni_recent_ws") || "[]"); } catch (_) { rec = []; }
    rec = [p, ...rec.filter(x => x !== p)].slice(0, 10);
    store.set("omni_recent_ws", JSON.stringify(rec)); renderRecent();
  }
  async function go(p, deep = false) {
    if (curPath && curPath !== p) history.push(curPath);
    const q = new URLSearchParams({ path: p || "" });
    if (deep && filterIn.value.trim()) q.set("search", filterIn.value.trim());
    if (hiddenBox.checked) q.set("hidden", "1");
    try {
      const d = await api("/api/browse?" + q);
      curPath = d.path; pathIn.value = d.path; setCrumbs(d.path);
      allEntries = d.entries; renderEntries();
      if (d.timed_out) toast("Search timed out; showing partial results. Refine the query to narrow it.", 5000);
      drivesBox.replaceChildren(...(d.drives || []).map(dr => h("button", { text: dr, onclick: () => go(dr) })));
    } catch (e) { toast(e.message); }
  }
  const backBtn = h("button", { text: "Back", title: "Back", "aria-label": "Back", onclick: () => { if (history.length) go(history.pop()); } });
  const upBtn = h("button", { text: "Up", title: "Parent folder",
    onclick: () => { const p = (curPath || "").replace(/[\\/]+$/, ""); const isWin = /^[A-Za-z]:$/.test(p);
      const up = isWin ? p + "\\" : (p.replace(/[\\/][^\\/]*$/, "") || (osWinPath() ? "C:\\" : "/")); go(up); } });
  const browseBtn = h("button", { text: "Use system picker", title: "Open the OS folder picker on the server's machine (the browser can't return a path string itself)",
    onclick: async () => {
      toast("Opening the folder picker on the server's desktop…", 4000);
      try {
        const r = await api("/api/workspace/pick", {});
        if (r.cancelled) return;
        pushRecent(r.workspace);
        try { S = await api("/api/state"); } catch (_) {}
        
        toast("Workspace changed to " + r.workspace);
        overlay.remove(); cleanupKeyHandler(); await refreshKeys(true);
      } catch (e) { toast(e.message, 6000); }
    } });
  const newFolderBtn = h("button", { text: "+ Folder", title: "Create a new folder in the current directory",
    onclick: async () => {
      if (!curPath) return toast("Still loading the folder: try again in a moment");
      const name = await promptDlg("New folder", "Name of the new folder in " + curPath + ":", "new-folder");
      if (name === null) return;
      const nv = name.trim();
      if (!nv) return;
      try {
        await api("/api/workspace/mkdir", { parent: curPath, name: nv });
        toast("Created " + nv);
        go(curPath);
      } catch (e) { toast(e.message, 6000); }
    } });
  const useBtn = h("button", { class: "primary", text: "Use this folder",
    onclick: async () => {
      if (!curPath) return toast("Still loading the folder: try again in a moment");
      const ok = await confirmDlg("Change workspace?",
        `Make "${curPath}" the workspace?\n\nFiles under this folder will be treated as "inside" and won't prompt for approval when the agent writes to them.`,
        "Use this folder");
      if (!ok) return;
      try { if (cb) await cb(curPath); pushRecent(curPath); overlay.remove(); cleanupKeyHandler(); }
      catch (e) { toast(e.message, 6000); }
    } });
  const pathBar = h("div", { class: "row" }, backBtn, upBtn, pathIn, newFolderBtn, browseBtn, useBtn);
  const dlg = h("div", { class: "dlg" },
    h("h3", { text: "Choose the folder Omni works in" }),
    recent, pathBar,
    h("div", { class: "row", style: "margin-top:6px" }, crumbs),
    h("div", { class: "row", style: "margin-top:6px" }, filterIn,
      h("label", { class: "tog" }, deepBox, " deep search"),
      h("label", { class: "tog" }, hiddenBox, " hidden")),
    drivesBox, listing,
    h("div", { class: "row", style: "justify-content:flex-end;margin-top:12px" },
      h("button", { text: "Cancel", onclick: () => { overlay.remove(); cleanupKeyHandler(); } })));
  overlay.append(dlg);
  overlay.onclick = e => { if (e.target === overlay) { overlay.remove(); cleanupKeyHandler(); } };
  document.body.append(overlay);
  renderRecent(); go(startPath || (S && S.workspace) || "");
  browseKeyHandler = e => { if (e.key === "Escape") { overlay.remove(); cleanupKeyHandler(); } };
  document.addEventListener("keydown", browseKeyHandler);
  function cleanupKeyHandler() { if (browseKeyHandler) { document.removeEventListener("keydown", browseKeyHandler); browseKeyHandler = null; } }
}
function osWinPath() { return /^[A-Za-z]:[\\/]/.test((S && S.workspace) || ""); }


/* ---------- command palette (Ctrl/Cmd K) ---------- */
const pal = { items: [], sel: 0 };
function paletteCommands() {
  const A = (label, hint, fn) => ({ label, hint, fn });
  const cmds = [A("New chat", "", newChat), A("Files", "in the workspace", openFiles), A("Change workspace", "", () => $("#wsChip").click()), A("Plan first", "look, then propose", () => setMode("plan")), A("Ask first", "the normal way", () => setMode("ask")), A("Voice typing", "Alt V", voiceStart), A("Save chat as Markdown", "", exportChat),
    ...TABS.map(t => A(t[1], "settings", () => openRight(t[0])))];
  for (const sEl of document.querySelectorAll("#sessions .sess")) {
    const nm = sEl.querySelector(".nm");
    if (nm) cmds.push(A(nm.textContent, "", () => sEl.click()));
  }
  return cmds;
}
function paletteRender() {
  const q = $("#palIn").value.trim().toLowerCase();
  const all = paletteCommands();
  pal.items = q ? all.filter(c => (c.label + " " + c.hint).toLowerCase().includes(q)) : all.slice(0, 14);
  pal.sel = Math.min(pal.sel, Math.max(0, pal.items.length - 1));
  const ul = $("#palList");
  ul.replaceChildren(...(pal.items.length ? pal.items.map((c, i) => {
    const li = h("li", { class: i === pal.sel ? "on" : "", role: "option", onclick: () => paletteRun(i) },
      h("span", { class: "grow", text: c.label }), c.hint ? h("small", { text: c.hint }) : null);
    return li;
  }) : [h("div", { class: "none", text: "No matching command." })]));
}
function paletteRun(i) {
  const c = pal.items[i]; if (!c) return;
  paletteClose(); setTimeout(c.fn, 0);
}
function paletteOpen() { $("#palette").classList.add("on"); $("#palIn").value = ""; pal.sel = 0; paletteRender(); $("#palIn").focus(); setTimeout(() => $("#palIn").focus(), 60); }
function paletteClose() { $("#palette").classList.remove("on"); }
$("#palIn").addEventListener("input", () => { pal.sel = 0; paletteRender(); });
$("#palIn").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { pal.sel = Math.min(pal.items.length - 1, pal.sel + 1); paletteRender(); e.preventDefault(); }
  else if (e.key === "ArrowUp") { pal.sel = Math.max(0, pal.sel - 1); paletteRender(); e.preventDefault(); }
  else if (e.key === "Enter") { paletteRun(pal.sel); e.preventDefault(); }
  else if (e.key === "Escape") { paletteClose(); }
});
$("#palette").addEventListener("mousedown", (e) => { if (e.target === $("#palette")) paletteClose(); });


/* ---------- keyboard ---------- */
$("#dlgYes").onclick = () => dlgDone && dlgDone(true); $("#dlgNo").onclick = () => dlgDone && dlgDone(false);
$("#dlgIn").addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); dlgDone && dlgDone(true); } });
$("#modalbg").addEventListener("mousedown", e => { if (e.target.id === "modalbg" && dlgDone) dlgDone(false); });
$("#settings").addEventListener("mousedown", e => { if (e.target.id === "settings") closeSettings(); });
$("#closeRight").onclick = closeSettings; $("#lightbox").onclick = () => $("#lightbox").classList.remove("on");
document.addEventListener("keydown", e => {
  if (e.isComposing) return; const mod = e.ctrlKey || e.metaKey, k = e.key.toLowerCase(), typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "");
  if (mod && k === "k") { e.preventDefault(); $("#palette").classList.contains("on") ? paletteClose() : paletteOpen(); return; }
  if (mod && e.shiftKey && k === "o") { e.preventDefault(); newChat(); return; }
  if (e.altKey && e.code === "KeyV") { e.preventDefault(); voiceStart(); return; }
  if (e.key === "Enter" && rec) { e.preventDefault(); voiceStop(true); return; }
  if (e.key === "Escape") {
    if (dlgDone) return dlgDone(false); if (rec) return voiceStop(false); if (pop) return closePop();
    for (const [s, f] of [["#lightbox", () => $("#lightbox").classList.remove("on")], ["#palette", paletteClose], ["#settings", closeSettings]]) if ($(s).classList.contains("on")) return f();
    if ($("#browse")) return; if ($("#app").classList.contains("leftopen")) return $("#app").classList.remove("leftopen");
    const ap = $("#ask [data-approve]"); if (ap && ap.contains(document.activeElement)) return ap.querySelector(".danger").click();
    if (busy && (!typing || document.activeElement === inp)) return doStop(); if ($("#app").classList.contains("stageopen") && !typing) closeStage(); return;
  }
  if (e.key === "/" && !typing && !mod && !$("#settings").classList.contains("on")) { e.preventDefault(); inp.focus(); }
});

/* ---------- start ---------- */
for (const [s, i] of [["#left-toggle", "side"], ["#expand-left", "side"], ["#attach", "clip"], ["#micBtn", "mic"], ["#send", "up"], ["#stop", "stop"], ["#scrollDown", "down"], ["#stclose", "x"], ["#closeRight", "x"], ["#voiceCancel", "bin"]]) $(s).append(ico(i));
for (const [s, i] of [["#newChat", "plus"], ["#navFiles", "folder"], ["#navSchedules", "clock"], ["#keysBtn", "gear"]]) $(s).prepend(ico(i));
$("#stop").firstChild.style.fill = "currentColor"; $("#newChat").onclick = newChat; $("#navFiles").onclick = openFiles; $("#navSchedules").onclick = () => openRight("schedules"); $("#keysBtn").onclick = () => openRight("keys"); $("#scrollDown").onclick = () => toBottom(true); $("#backdrop").onclick = () => $("#app").classList.remove("leftopen");
$("#left-toggle").onclick = () => { if (innerWidth <= 860) return $("#app").classList.remove("leftopen"); $("#app").classList.add("leftcollapsed"); store.set("omni_leftcollapsed", "1"); };
$("#expand-left").onclick = () => { if (innerWidth <= 860) return $("#app").classList.add("leftopen"); $("#app").classList.remove("leftcollapsed"); store.set("omni_leftcollapsed", "0"); };
$("#title").onclick = async () => { const t = await promptDlg("Rename chat", "", chatTitle); if (t && t.trim()) { await api("/api/session/rename", { session: sid, title: t.trim() }).catch(e => toast(e.message)); setTitle(t.trim()); loadSessions(); } };
$("#ctx").onclick = () => toast($("#ctx").title, 6000);
$("#wsChip").onclick = () => openBrowser((S && S.workspace) || "", async p => { const r = await api("/api/workspace/set", { path: p }); toast("Omni now works in " + r.workspace); await refreshKeys(true); loadCommands(); });
let tx = null; addEventListener("touchstart", e => { tx = [e.touches[0].clientX, e.touches[0].clientY]; }, { passive: true });
addEventListener("touchend", e => { if (!tx || innerWidth > 860) return; const dx = e.changedTouches[0].clientX - tx[0], dy = Math.abs(e.changedTouches[0].clientY - tx[1]); if (Math.abs(dx) > 70 && dy < 50) { if (dx > 0 && tx[0] < 28) $("#app").classList.add("leftopen"); else if (dx < 0) $("#app").classList.remove("leftopen"); } tx = null; }, { passive: true });
$("#starters").append(...[["search", "Research a topic and write it up with sources", "Research this topic, compare at least five good sources, and write a report with links: "], ["file", "Read a document and pull out what matters", "Read the attached document. Tell me the key points, the numbers that matter, and anything that looks wrong."], ["term", "Understand this project and find its bugs", "Read the project in the workspace, explain how it fits together, run its tests, and fix the bugs you can confirm."], ["globe", "Build a small web page and check it in a browser", "Build a single-page web app, open it in the browser, take a screenshot and fix what looks off. The app should: "]].map(([i, t, p]) => h("button", { onclick: () => { inp.value = p; autoGrow(); syncSend(); inp.focus(); inp.setSelectionRange(p.length, p.length); } }, ico(i), t)));
(async () => {
  if (store.get("omni_leftcollapsed") === "1") $("#app").classList.add("leftcollapsed"); drawPicks(); syncSend(); inp.value = store.get("omni_draft_" + sid) || ""; autoGrow(); syncSend();
  await refreshKeys(true, true, false); await loadChat(); loadSessions(); loadShellJobs(); loadCommands(); setInterval(loadShellJobs, 6000); if (!matchMedia("(pointer:coarse)").matches) inp.focus({ preventScroll: true });
})();
