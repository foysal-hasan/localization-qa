import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/localization-qa" + path, ...rest);
const PAGE = 50, POLL_MS = 1500;
const FILTERS = { "": "Open", error: "Errors", warning: "Warnings", info: "Notes", accepted: "Accepted" };
const SEVERITIES = { error: "Error", warning: "Warning", info: "Note" };
const TOKEN = /\{\{[^{}]+\}\}|\{\w*\}|%\(\w+\)\w|%(?:\d+\$)?[sd@]|<\/?[\w-]+[^<>]*>/g;
let list = [], check = null, shown = [], filter = "", timer = 0, typing = 0;

const plural = (n, one) => `${n.toLocaleString()} ${one}${n === 1 ? "" : "s"}`;
const waiting = (c) => c.status === "working" || c.ai_status === "working";
const note = (textContent) => el("p", { className: "note", textContent });
const failed = (e) => say(e.message, true);

// The page is drawn again while it waits for news. The keyboard focus stays where it was.
function keepFocus(box, draw) {
  const all = () => [...box.querySelectorAll("button, summary")], at = all().indexOf(document.activeElement);
  draw();
  if (at >= 0) all()[at]?.focus({ preventScroll: true });
}

// Saved checks
async function loadList(older = false) {
  const page = await api(`/checks?limit=${PAGE}` + (older ? `&before=${list.at(-1).id}` : ""));
  list = older ? [...list, ...page] : page;
  $("older").hidden = page.length < PAGE;
  renderList();
}
function renderList() {
  keepFocus($("checks"), () => $("checks").replaceChildren(...list.map((c) => {
    const state = { working: "Checking", failed: "Could not be checked" }[c.status] ?? plural(c.counts.error, "error");
    const b = action("", () => openCheck(c.id));
    b.append(el("span", { textContent: c.name }), el("small", { textContent: `${c.lang}, ${state}, ${new Date(c.created_at).toLocaleDateString()}` }));
    if (check?.id === c.id) b.setAttribute("aria-current", "true");
    return el("li", {}, b);
  })));
  if (!list.length) $("checks").append(el("li", { className: "soft", textContent: "No checks yet." }));
}

// New check
function showStart() {
  check = null; clearTimeout(timer);
  $("start").hidden = false; $("check").hidden = true;
  renderList();
}
async function read(input) {
  const file = input.files[0];
  if (!file) return "";
  try { return new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
  catch { throw new Error(`${file.name} is not UTF-8 text. Save it as UTF-8 first.`); }
}
async function send(body) {
  const saved = await api("/checks", "POST", body);
  list = [saved, ...list];
  await show(saved);
}
const form = $("add").elements;
form.target.onchange = () => { $("source-row").hidden = /\.pot?$/i.test(form.target.files[0]?.name ?? ""); };
$("add").onsubmit = (event) => {
  event.preventDefault();
  // Read now: the message pushes the form down, so the second click of a double click can land on this box.
  const ai = form.ai.checked;
  busy(event.submitter, "Uploading…", async () => {
    const files = {};
    for (const name of ["target", "source", "glossary", "limits"]) files[name] = await read(form[name]);
    if ($("source-row").hidden) files.source = "";
    await send({ ...files, name: form.target.files[0].name, lang: form.lang.value.trim(), ai });
    $("add").reset(); form.target.onchange();
  });
};
$("example").onclick = (e) => busy(e.target, "Loading…", async () => send(await api("/example")));

// One check
async function openCheck(id) {
  say("Loading…");
  try { await show(await api(`/checks/${id}`)); $("check").focus({ preventScroll: innerWidth > 680 }); say(""); } catch (e) { failed(e); }
}
async function show(fresh) {
  if (check?.id !== fresh.id) { filter = ""; shown = []; $("search").value = ""; }
  update(fresh);
  $("start").hidden = true; $("check").hidden = false;
  await loadFindings(Math.max(shown.length, PAGE));
  follow();
}
function update(fresh) {
  check = fresh;
  list = list.map((c) => (c.id === fresh.id ? fresh : c));
  renderList(); renderCheck();
}
function follow() {
  clearTimeout(timer);
  if (!check || !waiting(check)) return;
  const id = check.id;
  timer = setTimeout(async () => {
    try {
      const fresh = await api(`/checks/${id}`);
      if (check?.id === id) await show(fresh);
    } catch (e) { if (check?.id === id) { failed(e); follow(); } }
  }, POLL_MS);
}
async function loadFindings(count, from = []) {
  const { id } = check, wanted = filter, text = $("search").value.trim();
  const query = new URLSearchParams({ limit: PAGE, accepted: wanted === "accepted", q: text });
  if (SEVERITIES[wanted]) query.set("severity", wanted);
  let found = from, page = [];
  if (check.status === "ready") do {
    query.set("after", found.at(-1)?.position ?? 0);
    page = await api(`/checks/${id}/findings?${query}`);
    found = [...found, ...page];
  } while (page.length === PAGE && found.length < count);
  if (check?.id !== id || wanted !== filter || text !== $("search").value.trim()) return;
  shown = found;
  $("more").hidden = page.length < PAGE;
  keepFocus($("findings"), () => $("findings").replaceChildren(...shown.map(finding)));
  if (!shown.length) $("findings").append(el("li", { className: "soft", textContent: text ? "Nothing matches your search." : filter === "" && !check.accepted ? "No problems found by these checks." : "Nothing here." }));
}
function renderCheck() {
  const c = check, open = c.counts.error + c.counts.warning + c.counts.info;
  $("title").textContent = c.name;
  $("added").textContent = `${plural(c.strings, "string")}, target language ${c.lang}. Checked ${new Date(c.created_at).toLocaleString()} by ${c.created_by}`;
  $("state").replaceChildren(...state(c).filter(Boolean));
  $("results").hidden = c.status !== "ready";
  keepFocus($("filters"), () => $("filters").replaceChildren(...Object.entries(FILTERS).map(([key, name]) => {
    const b = action(`${name} ${key === "" ? open : key === "accepted" ? c.accepted : c.counts[key]}`, () => { filter = key; renderCheck(); loadFindings(PAGE).catch(failed); });
    b.setAttribute("aria-pressed", key === filter);
    return b;
  })));
}
function state(c) {
  if (c.status === "working") return [note("Checking the file. This takes a few seconds.")];
  if (c.status === "failed") return [note(c.error)];
  const parts = [c.left_out > 0 && note(`${c.left_out.toLocaleString()} more findings were left out, the least severe first. Fix these and check again.`)];
  if (c.ai_status === "working") parts.push(note(`The AI is reviewing the meaning. ${c.ai_total === null ? "" : `${c.ai_reviewed} of ${plural(c.ai_total, "string")} done.`}`));
  if (c.ai_error) parts.push(note(`The AI review stopped after ${plural(c.ai_reviewed, "string")}: ${c.ai_error}`));
  if (c.ai_status === "ready") parts.push(el("p", { className: "soft", textContent: `The AI reviewed the meaning of ${plural(c.ai_reviewed, "string")}. Ask a speaker of the language before you act on its comments.` }));
  if (["none", "failed"].includes(c.ai_status)) parts.push(el("div", { className: "row" }, action(c.ai_status === "failed" ? "Let the AI go on" : "Review the meaning with AI", (e) => busy(e.target, "Starting…", async () => show(await api(`/checks/${c.id}/review`, "POST")))), el("small", { textContent: "This sends the strings to Anthropic." })));
  if (c.ai_rejected.length) parts.push(el("details", {}, el("summary", { textContent: `${plural(c.ai_rejected.length, "AI comment")} failed a check` }), el("ul", {}, ...c.ai_rejected.map((textContent) => el("li", { textContent })))));
  return parts;
}
function marked(text) {
  const node = el("dd");
  let at = 0;
  for (const m of text.matchAll(TOKEN)) { node.append(text.slice(at, m.index), el("mark", { textContent: m[0] })); at = m.index + m[0].length; }
  node.append(text.slice(at));
  return node;
}
function finding(f) {
  const accept = action(f.accepted_by ? "Restore" : "Accept", (e) => busy(e.target, "Saving…", async () => {
    await api(`/checks/${check.id}/findings/${f.position}/accepted`, f.accepted_by ? "DELETE" : "PUT");
    const at = shown.indexOf(f);
    update(await api(`/checks/${check.id}`)); await loadFindings(shown.length);
    const next = $("findings").querySelectorAll(".top button");
    (next[Math.min(at, next.length - 1)] ?? $("search")).focus();
  }));
  accept.title = f.accepted_by ? "Show this finding again" : "Hide this finding in every check of this language until the text changes";
  const texts = f.source || f.target ? [el("dl", {}, el("dt", { textContent: "Source" }), marked(f.source || "(none)"), el("dt", { textContent: "Target" }), marked(f.target || "(none)"), ...(f.suggestion ? [el("dt", { textContent: "Suggestion" }), marked(f.suggestion)] : []))] : [];
  return el("li", {}, el("div", { className: "top" }, el("span", { className: `severity ${f.severity}`, textContent: `${SEVERITIES[f.severity]}: ${f.rule}${f.origin === "ai" ? " (AI)" : ""}` }), el("code", { textContent: f.key + (f.line ? `, line ${f.line}` : "") }), accept),
    el("p", { textContent: f.message }), f.accepted_by && el("small", { textContent: `Accepted by ${f.accepted_by}` }), ...texts);
}

$("search").oninput = () => { clearTimeout(typing); typing = setTimeout(() => check && loadFindings(PAGE).catch(failed), 250); };
$("more").onclick = (e) => busy(e.target, "Loading…", () => loadFindings(shown.length + PAGE, shown));
$("older").onclick = (e) => busy(e.target, "Loading…", () => loadList(true));
$("new").onclick = () => { say(""); showStart(); };
$("delete").onclick = (e) => { if (confirm(`Delete the check of “${check.name}” and its files?`)) busy(e.target, "Deleting…", async () => { await api(`/checks/${check.id}`, "DELETE"); await loadList(); showStart(); }); };

async function start() {
  await loadList();
  if (list.length) await show(await api(`/checks/${list[0].id}`)); else showStart();
}
say("Loading…");
showUser().then(start).then(() => say(""), failed);
