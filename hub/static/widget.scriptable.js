// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: orange; icon-glyph: project-diagram;

// Claude Hub widget, for the free app Scriptable (https://scriptable.app).
// Made by your own hub. Run it once inside Scriptable: it trades the one-time code below for a
// read-only key and keeps that in this phone's Keychain. Then add a Scriptable widget to the
// Home Screen or Lock Screen and choose this script. It only ever talks to your hub, over Tailscale.

const ORIGIN = "__HUB_ORIGIN__";
const CODE = "__PAIRING_CODE__";

const KEY = "claude-hub:" + ORIGIN;
const fm = FileManager.local();
const CACHE = fm.joinPath(fm.cacheDirectory(), "claude-hub-widget.json");
const C = {
  bg: Color.dynamic(new Color("#f5f4ef"), new Color("#1c1b19")),
  text: Color.dynamic(new Color("#1f1e1b"), new Color("#f2f0ea")),
  dim: Color.dynamic(new Color("#6d6a62"), new Color("#a5a198")),
  needs_you: Color.dynamic(new Color("#b4451f"), new Color("#f08a63")),
  working: Color.dynamic(new Color("#2f6f4f"), new Color("#7cc79f")),
};

const get = (k) => (Keychain.contains(k) ? Keychain.get(k) : null);

async function pair() {
  if (get(KEY + ":code") === CODE) return null;      // this script was connected before
  const r = new Request(ORIGIN + "/api/widget/pair");
  r.method = "POST";
  r.headers = { "Content-Type": "application/json" };
  r.body = JSON.stringify({ code: CODE });
  r.timeoutInterval = 15;
  let d = null;
  try { d = await r.loadJSON(); } catch (e) { return "Can't reach the hub. Is Tailscale on?"; }
  if (!d || !d.key) return "This code was used or is too old. Make a new script in Claude Hub, on its Phone page.";
  Keychain.set(KEY, d.key);
  Keychain.set(KEY + ":code", CODE);
  return null;
}

// {data, note}: fresh numbers, or the last ones with a word on why they are old
async function load() {
  const key = get(KEY);
  if (!key) return { data: null, note: "Run this script once in Scriptable" };
  let note = "Can't reach the hub";
  try {
    const r = new Request(ORIGIN + "/api/widget");
    r.headers = { Authorization: "Bearer " + key };
    r.timeoutInterval = 8;
    const d = await r.loadJSON();
    const code = r.response ? r.response.statusCode : 0;
    if (code === 200 && d && typeof d.needs_you === "number") {
      fm.writeString(CACHE, JSON.stringify(d));
      return { data: d, note: "" };
    }
    if (code === 401) return { data: null, note: "Not connected any more. Make a new script on the hub's Phone page" };
  } catch (e) { /* no Tailscale, or the PC is off */ }
  try { return { data: JSON.parse(fm.readString(CACHE)), note }; } catch (e) { return { data: null, note }; }
}

const time = (s) => {
  const f = new DateFormatter(), d = new Date(s * 1000);
  if (d.toDateString() === new Date().toDateString()) f.useNoDateStyle();
  else if (f.useShortDateStyle) f.useShortDateStyle();      // older than today: the time alone would mislead
  f.useShortTimeStyle();
  return f.string(d);
};
const jobsText = (d) => [d.jobs.running ? d.jobs.running + " running" : "", d.jobs.queued ? d.jobs.queued + " queued" : ""].filter(Boolean).join(", ");
const headline = (d) => (d.needs_you ? d.needs_you + (d.needs_you === 1 ? " needs you" : " need you")
  : d.working ? d.working + " working" : "All quiet");

function add(stack, text, font, color, lines = 1) {
  const t = stack.addText(text);
  t.font = font;
  if (color) t.textColor = color;
  t.lineLimit = lines;
  t.minimumScaleFactor = 0.7;
  return t;
}

function lockScreen(w, family, data, note) {
  // counts only: the Lock Screen shows them to anyone
  if (family === "accessoryInline") { add(w, note ? "Claude: no connection" : "Claude: " + headline(data), Font.body()); return; }
  if (family === "accessoryCircular") {
    const n = add(w, data && !note ? String(data.needs_you) : "?", Font.boldSystemFont(24));
    n.centerAlignText();
    add(w, "need you", Font.systemFont(9)).centerAlignText();
    return;
  }
  add(w, "Claude Hub", Font.semiboldSystemFont(12));
  add(w, data ? headline(data) : note, Font.boldSystemFont(15), null, 2);
  if (data) add(w, note ? note + ", " + time(data.at) : data.working + " working" + (jobsText(data) ? ", jobs: " + jobsText(data) : ""), Font.systemFont(11));
}

function homeScreen(w, family, data, note) {
  w.backgroundColor = C.bg;
  w.setPadding(14, 14, 12, 14);
  const top = w.addStack();
  add(top, "Claude Hub", Font.semiboldSystemFont(12), C.dim);
  top.addSpacer();
  if (data && family !== "small") add(top, data.pc, Font.systemFont(12), C.dim);
  w.addSpacer(6);
  if (!data) { add(w, note, Font.mediumSystemFont(14), C.text, 4); w.addSpacer(); return; }
  add(w, headline(data), Font.boldSystemFont(family === "small" ? 22 : 20), data.needs_you ? C.needs_you : data.working ? C.working : C.text, 2);
  if (family === "small") {
    w.addSpacer(4);
    if (data.needs_you && data.working) add(w, data.working + " working", Font.systemFont(13), C.text);
    if (jobsText(data)) add(w, "Jobs: " + jobsText(data), Font.systemFont(13), C.text);
  } else {
    w.addSpacer(6);
    for (const i of data.items.slice(0, family === "large" ? 4 : 3)) {
      const row = w.addStack();
      row.centerAlignContent();
      add(row, i.state === "needs_you" ? "●" : "○", Font.systemFont(9), C[i.state] || C.dim);
      row.addSpacer(6);
      add(row, i.title, Font.mediumSystemFont(13), C.text);
      row.addSpacer();
      add(row, i.reason || "working", Font.systemFont(11), C.dim);
      w.addSpacer(3);
    }
    if (jobsText(data)) add(w, "Jobs: " + jobsText(data), Font.systemFont(12), C.dim);
  }
  w.addSpacer();
  add(w, (note ? note + ", " : "") + "as of " + time(data.at), Font.systemFont(10), note ? C.needs_you : C.dim, 2);
}

function build(family, data, note) {
  const w = new ListWidget();
  w.url = ORIGIN + "/#/alerts";
  w.refreshAfterDate = new Date(Date.now() + 10 * 60 * 1000);      // iOS decides; usually every 15 to 60 minutes
  if (String(family).startsWith("accessory")) lockScreen(w, family, data, note); else homeScreen(w, family, data, note);
  return w;
}

if (config.runsInWidget) {
  const { data, note } = await load();
  Script.setWidget(build(config.widgetFamily || "small", data, note));
} else {
  const problem = await pair();
  if (problem) {
    const a = new Alert();
    a.title = "Not connected";
    a.message = problem;
    a.addAction("OK");
    await a.presentAlert();
  } else {
    const { data, note } = await load();
    await build("medium", data, note).presentMedium();
  }
}
Script.complete();
