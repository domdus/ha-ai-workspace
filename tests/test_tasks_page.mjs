/**
 * Tasks page: one form at a time, edited in the task's own card, with its own heading.
 * Run: node tests/test_tasks_page.mjs
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import {
  EMPTY_FORM_VALUE,
  agentWebAllowed,
  fieldHelperKey,
  clockValue,
  deleteText,
  formFromData,
  formHeading,
  formPlace,
  notifyOptions,
  scheduleText,
  statusChip,
  taskFormData,
  taskFormErrors,
  taskFormSchema,
  taskIndexById,
  taskMenuItems,
  taskEffortLevels,
} from "../custom_components/ai_workspace/www/tasks_page.js";
import { TASK_I18N, TASK_KEYS, TASK_VALUE_COUNTS, taskStrings } from "../custom_components/ai_workspace/www/tasks_i18n.js";

const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const read = (name) => readFileSync(new URL(name, www), "utf8");

// --- strings: every language has every key, the edit heading included ---
for (const [lang, count] of Object.entries(TASK_VALUE_COUNTS)) {
  assert.equal(count, TASK_KEYS.length, `${lang}: value count`);
  assert.ok(TASK_I18N[lang].task_edit_title, `${lang}: task_edit_title`);
  assert.notEqual(TASK_I18N[lang].task_edit_title, TASK_I18N[lang].tasks_new, `${lang}: edit heading differs from new`);
}
const de = taskStrings("de");
assert.equal(de.task_edit_title, "Aufgabe bearbeiten");
assert.equal(de.tasks_new, "Neue Aufgabe");

// --- heading ---
assert.equal(formHeading(null, de), "Neue Aufgabe");
assert.equal(formHeading({ id: "a" }, de), "Aufgabe bearbeiten");

// --- lookup by automation id ---
const tasks = [
  { id: "a", editable: true },
  { id: "b", editable: false },
  { id: "c", editable: true },
];
assert.equal(taskIndexById(tasks, "c"), 2);
assert.equal(taskIndexById(tasks, "x"), -1);
assert.equal(taskIndexById(tasks, ""), -1);
assert.equal(taskIndexById(undefined, "a"), -1);

// --- where the one form goes ---
assert.equal(formPlace(undefined, tasks), "closed", "no form open");
assert.equal(formPlace(null, tasks), "top", "new task: top of the page");
assert.equal(formPlace({ id: "a" }, tasks), "card", "edit: inside the card");
assert.equal(formPlace({ id: "b" }, tasks), "closed", "not parsable any more: no form");
assert.equal(formPlace({ id: "gone" }, tasks), "closed", "deleted meanwhile: no form");
assert.equal(formPlace({ id: "a" }, []), "closed");

// --- schedule text unchanged ---
assert.equal(scheduleText({ kind: "daily", time: "07:00" }, de, {}), "Täglich um 07:00");
assert.equal(scheduleText({ kind: "custom" }, de, {}), de.sched_custom);

// --- page wiring (source checks; the page needs a DOM) ---
const page = read("tasks_page.js");
assert.match(page, /tasks-form-title/, "form has a heading");
assert.match(page, /aria-labelledby/, "form is labelled by its heading");
assert.match(page, /actionsEl\.hidden = isOpen\(\)/, "New task button hidden while a form is open");
assert.match(page, /\.task-more, \.task-edit"\) : newBtn/, "cancel returns focus to the card's menu (or Edit) button");
assert.match(page, /prefers-reduced-motion: reduce/, "scrolling respects reduced motion");
assert.deepEqual(taskMenuItems({ editable: false, has_task: true }).map((item) => item.action), ["run", "editor", "delete"], "no Edit on rows the page cannot parse");
assert.match(page, /task-save-editor/, "save and open in automation editor stays");
const css = read("tasks.css");
assert.match(css, /\.task-card > \.tasks-form/, "form inside a card has no second card surface");
assert.match(css, /prefers-reduced-motion: no-preference[\s\S]*task-saved/, "saved highlight animates only without reduced motion");


// --- delete confirm: the sidebar's chat-delete dialog, never a native browser dialog ---
for (const lang of Object.keys(TASK_VALUE_COUNTS)) {
  const t = TASK_I18N[lang];
  assert.ok(t.delete_title, `${lang}: delete_title`);
  assert.notEqual(t.delete_title, t.delete, `${lang}: heading names the task`);
  assert.match(t.delete_confirm, /\{name\}/, `${lang}: delete sentence names the task`);
}
assert.equal(de.delete_title, "Aufgabe löschen");
assert.equal(de.delete, "Löschen");
assert.equal(
  deleteText({ name: "Welt-Nachrichten: Was ist über Nacht passiert" }, de),
  "„Welt-Nachrichten: Was ist über Nacht passiert“ und die zugehörige Automation löschen?",
);
assert.equal(deleteText({}, de), "„“ und die zugehörige Automation löschen?");
assert.match(page, /await options\.confirm\(s\.delete_title, deleteText\(row, s\), s\.delete\)/, "delete asks via the passed dialog");
const chat = read("chat.js");
assert.match(chat, /openChat: \(id\) => goToSession\(id\),\s*confirm: askConfirm,/, "chat.js passes its askConfirm");
const ask = chat.slice(chat.indexOf("function askConfirm("), chat.indexOf("function askAlert("));
assert.match(ask, /setAttribute\("variant", "danger"\)/, "red destructive primary button");
assert.doesNotMatch(ask, /t\("cancel"\)/, "no Cancel button (the X cancels)");
assert.match(ask, /setAttribute\("header-title", title\)/, "X and heading in one row (HA dialog header)");
// No native confirm/alert/prompt anywhere in the frontend.
for (const name of readdirSync(www).filter((f) => f.endsWith(".js"))) {
  const code = read(name).replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  assert.doesNotMatch(code, /(^|[^\w.$])(window\.)?(confirm|alert|prompt)\s*\(/m, `${name}: native dialog`);
}

// --- ha-form: HA's selectors instead of native widgets ---
assert.equal(clockValue("07:00:00"), "07:00");
assert.equal(clockValue("7:5"), "07:05");
assert.equal(clockValue(""), "");
const fresh = taskFormData(null);
assert.equal(fresh.kind, "daily");
assert.equal(fresh.time, "07:00");
assert.equal(fresh.target, "chat");
assert.equal(fresh.agent, EMPTY_FORM_VALUE, "default agent is HA select's empty stand-in");
const names = (schema) => schema.flatMap((item) => (item.type === "grid" ? item.schema.map((sub) => sub.name) : [item.name]));
const ctx = { agents: [{ id: "claude", label: "Claude" }], notify: [{ id: "notify.mobile_app_pixel", label: "Pixel 8" }], days: { mon: "Montag" } };
let schema = taskFormSchema(fresh, de, ctx);
assert.deepEqual(names(schema), ["name", "prompt", "kind", "time", "agent", "target", "allow_web", "allow_changes"], "daily: time, no push target");
const field = (schema, name) => schema.flatMap((item) => (item.type === "grid" ? item.schema : [item])).find((item) => item.name === name);
assert.deepEqual(field(schema, "time").selector, { time: { no_second: true } }, "HA time input, no clock dialog");
assert.deepEqual(field(schema, "prompt").selector, { text: { multiline: true } });
assert.deepEqual(field(schema, "allow_changes").selector, { boolean: {} }, "HA switch");
assert.deepEqual(field(schema, "kind").selector.select.options.map((o) => o.label), ["Täglich", "Wöchentlich", "Intervall", de.sched_custom]);
assert.deepEqual(field(schema, "agent").selector.select.options.map((o) => o.label), ["Standard-Agent", "Claude"]);
assert.deepEqual(field(schema, "target").selector.select.options.map((o) => o.label), ["Aufgaben-Chat", "Push-Nachricht", "Aufgaben-Chat und Push"]);
schema = taskFormSchema({ ...fresh, kind: "weekly", target: "both" }, de, ctx);
assert.deepEqual(names(schema), ["name", "prompt", "kind", "weekdays", "time", "agent", "target", "notify", "allow_web", "allow_changes"]);
assert.equal(field(schema, "weekdays").selector.select.multiple, true);
assert.equal(field(schema, "weekdays").selector.select.options[0].label, "Montag");
assert.equal(field(schema, "notify").selector.select.custom_value, true, "push target: own value allowed");
schema = taskFormSchema({ ...fresh, kind: "interval" }, de, ctx);
assert.deepEqual(names(schema), ["name", "prompt", "kind", "every", "unit", "agent", "target", "allow_web", "allow_changes"]);
assert.equal(field(schema, "every").selector.number.mode, "box");
assert.deepEqual(names(taskFormSchema({ ...fresh, kind: "custom" }, de, ctx)), ["name", "prompt", "kind", "agent", "target", "allow_web", "allow_changes"]);

// push targets: "None" first, then the backend's order; an unknown current value stays as it is
assert.deepEqual(notifyOptions(ctx.notify, EMPTY_FORM_VALUE, de), [
  { value: EMPTY_FORM_VALUE, label: "Keine" },
  { value: "notify.mobile_app_pixel", label: "Pixel 8" },
]);
assert.deepEqual(notifyOptions(ctx.notify, "notify.old_phone", de)[1], { value: "notify.old_phone", label: "notify.old_phone" });

// round trip: ha-form data -> build form
const row = {
  id: "a", task_name: "News", prompt: "Was gibt es Neues?", agent: "claude", target: "push", notify: "notify.mobile_app_pixel",
  allow_changes: true, schedule: { kind: "weekly", time: "06:30", weekdays: ["fri", "mon"] },
};
const data = taskFormData(row);
assert.deepEqual(formFromData({ ...data, time: "06:30:00" }, row), {
  name: "News", prompt: "Was gibt es Neues?", schedule: { kind: "weekly", time: "06:30", weekdays: ["mon", "fri"] },
  agent: "claude", effort: "", target: "push", notify: "notify.mobile_app_pixel", allow_changes: true, allow_web: true,
});

// Effort: only for agents whose model takes one; Standard is the agent's own; a saved level stays.
assert.equal(taskFormData(row).effort, EMPTY_FORM_VALUE, "no effort: the agent's own");
assert.equal(formFromData({ ...data, effort: "high" }, row).effort, "high");
assert.equal(formFromData({ ...data, effort: EMPTY_FORM_VALUE }, row).effort, "", "Standard sends empty");
const effortCtx = {
  agents: [{ id: "claude", label: "Claude", efforts: ["low", "medium", "high", "xhigh", "max"] }, { id: "local", label: "Local", efforts: [] }],
  default_efforts: ["low", "medium", "high"],
};
assert.deepEqual(taskEffortLevels("claude", effortCtx), ["low", "medium", "high", "xhigh", "max"]);
assert.deepEqual(taskEffortLevels("local", effortCtx), [], "model without effort: no field");
assert.deepEqual(taskEffortLevels(EMPTY_FORM_VALUE, effortCtx), ["low", "medium", "high"], "default agent's levels");
assert.deepEqual(taskEffortLevels("local", effortCtx, "high"), ["high"], "a saved level stays offered");
let effortField = field(taskFormSchema({ ...data, agent: "claude" }, de, effortCtx), "effort");
assert.deepEqual(effortField.selector.select.options.map((item) => item.value), [EMPTY_FORM_VALUE, "low", "medium", "high", "xhigh", "max"]);
assert.equal(effortField.selector.select.options[0].label, de.task_effort_default);
assert.equal(effortField.selector.select.options[3].label, "Hoch", "level names from the chat strings");
assert.equal(fieldHelperKey(effortField), "task_effort_hint");
assert.equal(field(taskFormSchema({ ...data, agent: "local" }, de, effortCtx), "effort"), undefined, "hidden without levels");
assert.match(page, /<select name="effort" id="ai-task-effort">/, "native fallback has the field too");
assert.equal(formFromData({ ...data, allow_web: false }, row).allow_web, false, "web search can be switched off");

// Allow web search: on for new and old tasks, independent of Allow changes, disabled when the agent has no internet
assert.equal(fresh.allow_web, true, "new task: web search on");
assert.equal(taskFormData({ task_name: "Old", prompt: "x" }).allow_web, true, "task saved before the option: on");
assert.equal(taskFormData({ task_name: "Off", prompt: "x", allow_web: false }).allow_web, false);
assert.equal(fresh.allow_changes, false, "web search does not need Allow changes");
const webCtx = { agents: [{ id: "claude", label: "Claude", web: true }, { id: "local", label: "Local", web: false }], default_web: false };
assert.equal(agentWebAllowed("claude", webCtx), true);
assert.equal(agentWebAllowed("local", webCtx), false, "agent kill switch");
assert.equal(agentWebAllowed(EMPTY_FORM_VALUE, webCtx), false, "default agent follows default_web");
assert.equal(agentWebAllowed("unknown", webCtx), true, "unknown agent: backend decides");
let webField = field(taskFormSchema({ ...fresh, agent: "local" }, de, webCtx), "allow_web");
assert.equal(webField.disabled, true, "disabled when the agent's Allow internet is off");
assert.equal(fieldHelperKey(webField), "task_allow_web_off", "disabled switch says why");
webField = field(taskFormSchema({ ...fresh, agent: "claude" }, de, webCtx), "allow_web");
assert.equal(webField.disabled, false);
assert.deepEqual(webField.selector, { boolean: {} }, "HA switch");
assert.equal(fieldHelperKey(webField), "task_allow_web_hint");
assert.equal(de.task_allow_web, "Websuche erlauben");
assert.deepEqual(formFromData({ ...fresh, name: "x", prompt: "y" }, null).agent, "", "default agent sends empty");
assert.deepEqual(formFromData({ ...fresh, kind: "custom" }, null).schedule, { kind: "daily", time: "07:00" }, "new task cannot start custom");
assert.deepEqual(formFromData({ ...fresh, kind: "interval", every: 15, unit: "minutes" }, null).schedule, { kind: "interval", every: 15, unit: "minutes" });

// validation marks the fields
assert.deepEqual(Object.keys(taskFormErrors(fresh, de)), ["name", "prompt"]);
assert.equal(taskFormErrors(fresh, de).name, "Pflichtfeld");
assert.deepEqual(Object.keys(taskFormErrors({ ...data, notify: EMPTY_FORM_VALUE }, de)), ["notify"], "push needs a target");
assert.deepEqual(Object.keys(taskFormErrors({ ...data, weekdays: [] }, de)), ["weekdays"]);
assert.deepEqual(Object.keys(taskFormErrors({ ...data, kind: "interval", every: 0 }, de)), ["every"]);
assert.deepEqual(taskFormErrors(data, de), {});

// list rows: status chips and the overflow menu
assert.equal(statusChip({}, de).kind, "never");
assert.equal(statusChip({ last_status: "ok" }, de).text, "OK");
assert.equal(statusChip({ last_status: "error" }, de).kind, "bad");
assert.equal(statusChip({ last_status: "running" }, de).kind, "running");
const menu = taskMenuItems({ editable: true, has_task: false });
assert.deepEqual(menu.map((item) => item.action), ["run", "edit", "editor", "delete"]);
assert.equal(menu[0].disabled, true, "run needs a task step");
assert.equal(menu[3].danger, true, "delete is the danger item");
assert.match(page, /<ha-dropdown class="task-menu"/, "row actions in HA's overflow menu");
assert.match(page, /<ha-switch class="task-enabled"/, "HA switch for on/paused");
assert.match(page, /document\.createElement\("ha-form"\)/, "form built with ha-form");
assert.match(page, /renderNativeFields\(row\)/, "native fields stay as fallback");
assert.match(page, /"task-save", "accent"/, "Save is the primary ha-button");
assert.match(page, /"task-cancel", "plain"/, "Cancel is a text button");
assert.match(css, /\.task-chip\.bad/, "status chips");

console.log("tasks page: ok");
