/**
 * HA dropdowns (ha_select.js): native <select>s become Home Assistant's ha-select, with the hidden
 * native select as the value source, and a native fallback without ha-select.
 * Run: node tests/test_ha_select.mjs
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";

// --- minimal DOM: just enough for upgradeSelect ---
class FakeEl {
  constructor(tag) {
    this.localName = tag;
    this.dataset = {};
    this.attrs = {};
    this.listeners = {};
    this.hidden = false;
    this.className = "";
  }
  setAttribute(key, value) {
    this.attrs[key] = String(value);
  }
  getAttribute(key) {
    return this.attrs[key] ?? null;
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  dispatchEvent(event) {
    (this.listeners[event.type] || []).forEach((fn) => fn(event));
    return true;
  }
  after(node) {
    this.next = node;
  }
}
class FakeHaSelect extends FakeEl {
  constructor() {
    super("ha-select");
    this.options = [];
  }
}
let defined = false;
globalThis.customElements = { get: (name) => (defined && name === "ha-select" ? FakeHaSelect : undefined) };
globalThis.document = { createElement: (tag) => (tag === "ha-select" ? new FakeHaSelect() : new FakeEl(tag)) };

const { EMPTY_VALUE, eventInOpenHaSelect, fromHaValue, haOptions, haSelectOpen, haSelectReady, toHaValue, upgradeSelect } = await import(
  "../custom_components/ai_workspace/www/ha_select.js"
);

function nativeSelect(options, value) {
  const select = new FakeEl("select");
  select.options = options.map(([v, label]) => ({ value: v, label, textContent: label }));
  select.value = value;
  return select;
}

// --- values: "" (the "default agent" option) survives the round trip ---
assert.equal(toHaValue(""), EMPTY_VALUE);
assert.equal(toHaValue("push"), "push");
assert.equal(fromHaValue(EMPTY_VALUE), "");
assert.equal(fromHaValue("push"), "push");
assert.equal(fromHaValue(undefined), undefined, "cleared stays undefined");
assert.deepEqual(
  haOptions(nativeSelect([["", "Standard"], ["chat", "Aufgaben-Chat"]], "")),
  [
    { value: EMPTY_VALUE, label: "Standard" },
    { value: "chat", label: "Aufgaben-Chat" },
  ],
);

// --- fallback: no ha-select, the native select stays ---
const plain = nativeSelect([["chat", "Aufgaben-Chat"], ["push", "Push-Nachricht"]], "chat");
assert.equal(haSelectReady(), false);
assert.equal(upgradeSelect(plain, { label: "Zustellung" }), null);
assert.equal(plain.hidden, false, "native select stays visible");

// --- upgrade ---
defined = true;
assert.equal(haSelectReady(), true);
const select = nativeSelect([["chat", "Aufgaben-Chat"], ["push", "Push-Nachricht"], ["both", "Aufgaben-Chat und Push"]], "chat");
const caption = new FakeEl("label");
const ha = upgradeSelect(select, { label: "Zustellung", className: "task-ha-select", hide: [caption] });
assert.ok(ha, "ha-select created");
assert.equal(select.next, ha, "ha-select sits right after the native select");
assert.equal(ha.label, "Zustellung", "floating label");
assert.equal(ha.value, "chat");
assert.equal(ha.options.length, 3);
assert.equal(select.hidden, true, "native select hidden");
assert.equal(select.tabIndex, -1, "native select out of the tab order");
assert.equal(select.getAttribute("aria-hidden"), "true");
assert.equal(caption.hidden, true, "old label replaced by the floating label");
assert.equal(upgradeSelect(select, { label: "x" }), null, "never twice");

const changes = [];
select.addEventListener("change", (event) => changes.push([event.bubbles, select.value]));
ha.dispatchEvent({ type: "selected", detail: { value: "both" } });
assert.equal(select.value, "both", "native value follows the HA dropdown");
assert.deepEqual(changes, [[true, "both"]], "one bubbling change event");
ha.dispatchEvent({ type: "selected", detail: { value: "both" } });
assert.equal(changes.length, 1, "same value: no change event");
ha.dispatchEvent({ type: "selected", detail: { value: undefined } });
assert.equal(select.value, "both", "clearing keeps the value");

const agent = nativeSelect([["", "Standard"], ["conversation.x", "X"]], "");
const agentHa = upgradeSelect(agent, { label: "Agent" });
assert.equal(agentHa.value, EMPTY_VALUE);
agentHa.dispatchEvent({ type: "selected", detail: { value: "conversation.x" } });
agentHa.dispatchEvent({ type: "selected", detail: { value: EMPTY_VALUE } });
assert.equal(agent.value, "", "default agent picked again");

const unit = nativeSelect([["minutes", "Minuten"]], "minutes");
const unitHa = upgradeSelect(unit, { ariaLabel: "Alle" });
assert.equal(unitHa.label, undefined, "label-less field");
assert.equal(unitHa.getAttribute("aria-label"), "Alle", "still named for screen readers");

// --- Escape inside an open menu belongs to the menu ---
assert.equal(haSelectOpen(ha), false);
ha._opened = true;
assert.equal(haSelectOpen(ha), true);
assert.equal(eventInOpenHaSelect({ composedPath: () => [new FakeEl("div"), ha] }), true);
ha._opened = false;
assert.equal(eventInOpenHaSelect({ composedPath: () => [ha] }), false);
assert.equal(eventInOpenHaSelect({}), false);

// --- wiring (source checks) ---
const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const read = (name) => readFileSync(new URL(name, www), "utf8");
const page = read("tasks_page.js");
for (const name of ["kind", "unit", "agent", "target"]) {
  assert.match(page, new RegExp(`<select name="${name}"`), `${name}: native select markup (fallback)`);
  assert.match(page, new RegExp(`\\{ name: "${name}"`), `${name}: upgraded to ha-select`);
}
assert.match(page, /const seq = \+\+formSeq;[\s\S]*upgradeSelects\(seq\)/, "every native (fallback) form upgrades its selects");
assert.match(page, /seq === formSeq && !formEl\.hidden && !haForm && haSelectReady\(\)/, "late upgrade only for the current native form, no retry loop");
assert.match(page, /!eventInOpenPopup\(event\)/, "Escape in an open dropdown keeps the form open");
assert.match(page, /if \(eventInOpenHaSelect\(event\)\) return true;/, "open ha-select counts as an open popup");
assert.doesNotMatch(page, /<label>[^<]*<select/, "no select inside a <label> (the ha-select must not sit in one)");
const css = read("tasks.css");
assert.match(css, /\.tasks-form \[hidden\][\s\S]*display: none !important/, "hidden native select and label stay hidden");
assert.match(css, /ha-select\.task-ha-select/, "ha-select styled in the form");
const chat = read("chat.js");
assert.match(chat, /ensureHa: ensureHaComponents,/, "chat.js lets the Tasks page load ha-select");
assert.match(chat, /upgradeApprovalSelect\(input, name\)/, "elicitation choices use the HA dropdown");
assert.match(chat, /field\.kind === "enum" \? "div" : "label"/, "choice field is not a <label>");

// Every native select in www/ is a fallback behind an ha-select (or the usage filter's own fallback).
const NATIVE_OK = { "tasks_page.js": 4, "chat.js": 2, "ha_select.js": Infinity };
for (const file of readdirSync(www).filter((name) => name.endsWith(".js"))) {
  const count = (read(file).match(/<select\b|createElement\("select"\)/g) || []).length;
  assert.ok(count <= (NATIVE_OK[file] || 0), `${file}: ${count} native select(s) without an HA dropdown`);
}

console.log("ha select ok");
