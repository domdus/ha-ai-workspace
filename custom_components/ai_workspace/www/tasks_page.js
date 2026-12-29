// The Tasks page ("Aufgaben"): agent prompts that run as Home Assistant automations.
//
// Saving and deleting go through Home Assistant's automation config API
// (config/automation/config/<id>), the automation editor's own path. AI Workspace only builds the
// config (/api/ai_workspace/tasks/build), lists the automations with its label, and adds the label.
const CACHE = new URL(import.meta.url).search;
const { taskStrings } = await import(`./tasks_i18n.js${CACHE}`);
const { upgradeSelect, haSelectReady, eventInOpenHaSelect, EMPTY_VALUE, toHaValue, fromHaValue } = await import(
  `./ha_select.js${CACHE}`
);

const API = "/api/ai_workspace/tasks";
/** Value of "Default agent" / "None" in the HA selects (HA treats "" as unset). */
export const EMPTY_FORM_VALUE = EMPTY_VALUE;
const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

const esc = (value) =>
  String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");

function weekdayNames(lang, style = "short") {
  // 2024-01-01 was a Monday.
  const format = new Intl.DateTimeFormat(lang || undefined, { weekday: style });
  return Object.fromEntries(WEEKDAYS.map((day, i) => [day, format.format(new Date(Date.UTC(2024, 0, 1 + i, 12)))]));
}

export function scheduleText(schedule, s, days) {
  const kind = schedule?.kind || "custom";
  if (kind === "daily") return s.daily_at.replace("{time}", schedule.time || "");
  if (kind === "weekly") {
    const names = (schedule.weekdays || []).map((day) => days[day] || day).join(", ");
    return s.days_at.replace("{days}", names).replace("{time}", schedule.time || "");
  }
  if (kind === "interval") return (schedule.unit === "minutes" ? s.every_min : s.every_h).replace("{n}", String(schedule.every || ""));
  return s.sched_custom;
}

/** Heading of the task form: editing an existing task or creating a new one. */
export function formHeading(row, s) {
  return row ? s.task_edit_title : s.tasks_new;
}

/** The sentence of the delete confirm: "„<name>“ und die zugehörige Automation löschen?". */
export function deleteText(row, s) {
  return s.delete_confirm.replace("{name}", row?.name || "");
}

/** Index of the task with this automation id in the list, or -1. */
export function taskIndexById(tasks, id) {
  if (!id) return -1;
  return (tasks || []).findIndex((row) => row?.id === id);
}

/**
 * Where the one task form goes: "top" for a new task, "card" inside the edited task's card,
 * or "closed" when the edited task is gone (deleted elsewhere, or no longer editable here).
 */
export function formPlace(editing, tasks) {
  if (editing === undefined || editing === false) return "closed";
  if (!editing) return "top";
  const row = (tasks || [])[taskIndexById(tasks, editing.id)];
  return row?.editable ? "card" : "closed";
}

/**
 * The form's dropdowns: native select markup, each turned into HA's ha-select when it is defined.
 * label: the floating label (its <label for> then hides); "" keeps the field label-less
 * (schedule kind sits under its legend, the unit next to "Every").
 */
export const TASK_SELECTS = [
  { name: "kind", label: "", aria: "task_schedule" },
  { name: "unit", label: "", aria: "task_every" },
  { name: "agent", label: "task_agent" },
  { name: "effort", label: "task_effort" },
  { name: "target", label: "task_target" },
];

/** Every effort level, lowest first (effort.js has the chat's copy). */
export const TASK_EFFORT_LEVELS = ["minimal", "low", "medium", "high", "xhigh", "max"];

/**
 * Effort levels the task's agent takes (its own model). ctx: { agents: [{id, efforts}], default_efforts }.
 * A level the task already has stays offered, so editing never drops it silently.
 */
export function taskEffortLevels(agent, ctx = {}, current = "") {
  const id = fromHaValue(agent) || "";
  const found = id ? (ctx.agents || []).find((item) => String(item.id) === String(id)) : null;
  const raw = id ? found?.efforts || [] : ctx.default_efforts || [];
  const have = fromHaValue(current) || "";
  return TASK_EFFORT_LEVELS.filter((level) => raw.includes(level) || level === have);
}

// --- The form as Home Assistant's own ha-form (the editor dialogs' selectors) ---------------------

/** HA elements the page uses; the page works without them (native fields and buttons). */
export const TASK_HA_COMPONENTS = ["ha-form", "ha-button", "ha-switch", "ha-icon-button", "ha-icon", "ha-dropdown", "ha-dropdown-item"];

const defined = (name) => typeof customElements !== "undefined" && Boolean(customElements.get(name));

/** "07:00:00" / "7:5" -> "07:05"; "" stays "". */
export function clockValue(value) {
  const match = /^(\d{1,2}):(\d{1,2})/.exec(String(value || "").trim());
  if (!match) return "";
  return `${match[1].padStart(2, "0")}:${match[2].padStart(2, "0")}`;
}

/** The ha-form data of a task (or of a new one). Empty choices use EMPTY_VALUE (HA's select treats "" as unset). */
export function taskFormData(row) {
  const sched = row?.schedule?.kind ? row.schedule : { kind: "daily", time: "07:00" };
  return {
    name: row?.task_name || row?.name || "",
    prompt: row?.prompt || "",
    kind: sched.kind,
    time: clockValue(sched.time) || "07:00",
    weekdays: [...(sched.weekdays || [])],
    every: Number(sched.every) || 1,
    unit: sched.unit === "minutes" ? "minutes" : "hours",
    agent: toHaValue(row?.agent || ""),
    effort: toHaValue(row?.effort || ""),
    target: row?.target || "chat",
    notify: toHaValue(row?.notify || ""),
    allow_changes: Boolean(row?.allow_changes),
    // On unless the task switched it off (tasks from before the option have none: on).
    allow_web: row?.allow_web !== false,
  };
}

/**
 * Whether the task's agent may use the web at all (its own Allow internet). ctx: { agents, default_web }.
 * Unknown agents count as allowed; the backend checks again on every run.
 */
export function agentWebAllowed(agent, ctx = {}) {
  const id = fromHaValue(agent) || "";
  if (!id) return ctx.default_web !== false;
  const found = (ctx.agents || []).find((item) => String(item.id) === String(id));
  return found ? found.web !== false : true;
}

/** ha-form data -> the form the build endpoint takes (same shape as the native form's readForm). */
export function formFromData(data, editing) {
  const kind = data.kind || "daily";
  const schedule = { kind };
  if (kind === "daily" || kind === "weekly") schedule.time = clockValue(data.time);
  if (kind === "weekly") schedule.weekdays = WEEKDAYS.filter((day) => (data.weekdays || []).includes(day));
  if (kind === "interval") Object.assign(schedule, { every: Number(data.every), unit: data.unit === "minutes" ? "minutes" : "hours" });
  if (kind === "custom" && !editing) Object.assign(schedule, { kind: "daily", time: clockValue(data.time) || "07:00" });
  return {
    name: String(data.name || "").trim().slice(0, 120),
    prompt: String(data.prompt || "").trim(),
    schedule,
    agent: fromHaValue(data.agent) || "",
    effort: fromHaValue(data.effort) || "",
    target: data.target || "chat",
    notify: String(fromHaValue(data.notify) || "").trim(),
    allow_changes: Boolean(data.allow_changes),
    allow_web: data.allow_web !== false,
  };
}

/**
 * Push targets as select options: what the backend lists (own phones first, by device name), "None",
 * and the current value as it is when the list does not know it.
 */
export function notifyOptions(notify, current, s) {
  const options = (notify || []).map((item) => ({ value: String(item.id), label: String(item.label || item.id) }));
  const value = fromHaValue(current) || "";
  if (value && !options.some((item) => item.value === value)) options.unshift({ value, label: value });
  return [{ value: EMPTY_VALUE, label: s.notify_none }, ...options];
}

/** Field errors of the ha-form (name -> text); empty when the form can be saved. */
export function taskFormErrors(data, s) {
  const errors = {};
  if (!String(data.name || "").trim()) errors.name = s.field_required;
  if (!String(data.prompt || "").trim()) errors.prompt = s.field_required;
  if ((data.kind === "daily" || data.kind === "weekly") && !clockValue(data.time)) errors.time = s.field_required;
  if (data.kind === "weekly" && !(data.weekdays || []).length) errors.weekdays = s.field_required;
  if (data.kind === "interval") {
    const every = Number(data.every);
    if (!Number.isInteger(every) || every < 1 || every > 59) errors.every = s.field_required;
  }
  if (data.target !== "chat" && !fromHaValue(data.notify)) errors.notify = s.field_required;
  return errors;
}

/**
 * The ha-form schema for the current data: schedule fields follow the schedule kind, the push target
 * shows only when the result goes out as a push.
 * ctx: { agents: [{id,label,web}], default_web, notify: [{id,label}], days: {mon: "Monday", ...} }
 * Allow web search is disabled (with its own hint) when the agent's Allow internet is off.
 */
export function taskFormSchema(data, s, ctx = {}) {
  const select = (options, extra = {}) => ({ select: { mode: "dropdown", options, ...extra } });
  const schema = [
    { name: "name", required: true, selector: { text: {} } },
    { name: "prompt", required: true, selector: { text: { multiline: true } } },
    {
      name: "kind",
      required: true,
      selector: select([
        { value: "daily", label: s.sched_daily },
        { value: "weekly", label: s.sched_weekly },
        { value: "interval", label: s.sched_interval },
        { value: "custom", label: s.sched_custom },
      ]),
    },
  ];
  const kind = data.kind;
  if (kind === "weekly") {
    schema.push({
      name: "weekdays",
      required: true,
      selector: { select: { mode: "list", multiple: true, options: WEEKDAYS.map((day) => ({ value: day, label: ctx.days?.[day] || day })) } },
    });
  }
  if (kind === "daily" || kind === "weekly") schema.push({ name: "time", required: true, selector: { time: { no_second: true } } });
  if (kind === "interval") {
    schema.push({
      type: "grid",
      name: "",
      schema: [
        { name: "every", required: true, selector: { number: { min: 1, max: 59, step: 1, mode: "box" } } },
        { name: "unit", required: true, selector: select([{ value: "minutes", label: s.unit_minutes }, { value: "hours", label: s.unit_hours }]) },
      ],
    });
  }
  schema.push({
    name: "agent",
    required: true,
    selector: select([{ value: EMPTY_VALUE, label: s.task_agent_default }, ...(ctx.agents || []).map((agent) => ({ value: String(agent.id), label: String(agent.label || agent.id) }))]),
  });
  // Effort only when the agent's model takes one (or the task already has a level).
  const levels = taskEffortLevels(data.agent, ctx, data.effort);
  if (levels.length) {
    schema.push({
      name: "effort",
      required: true,
      selector: select([{ value: EMPTY_VALUE, label: s.task_effort_default }, ...levels.map((level) => ({ value: level, label: s[`effort_${level}`] || level }))]),
    });
  }
  schema.push({
    name: "target",
    required: true,
    selector: select([
      { value: "chat", label: s.target_chat },
      { value: "push", label: s.target_push },
      { value: "both", label: s.target_both },
    ]),
  });
  if (data.target && data.target !== "chat") {
    schema.push({ name: "notify", required: true, selector: select(notifyOptions(ctx.notify, data.notify, s), { custom_value: true }) });
  }
  schema.push({ name: "allow_web", selector: { boolean: {} }, disabled: !agentWebAllowed(data.agent, ctx) });
  schema.push({ name: "allow_changes", selector: { boolean: {} } });
  return schema;
}

const FIELD_LABELS = {
  name: "task_name",
  prompt: "task_prompt",
  kind: "task_schedule",
  weekdays: "task_weekdays",
  time: "task_time",
  every: "task_every",
  unit: "task_unit",
  agent: "task_agent",
  effort: "task_effort",
  target: "task_target",
  notify: "task_notify",
  allow_changes: "task_allow_changes",
  allow_web: "task_allow_web",
};
const FIELD_HELPERS = {
  prompt: "task_prompt_hint",
  effort: "task_effort_hint",
  allow_changes: "task_allow_changes_hint",
  allow_web: "task_allow_web_hint",
};

/** Helper text key of a form field; a disabled web switch says why. */
export function fieldHelperKey(schema) {
  if (schema?.name === "allow_web" && schema.disabled) return "task_allow_web_off";
  return FIELD_HELPERS[schema?.name];
}

/** Menu entries of a task row: [action, label key, danger]. */
export function taskMenuItems(row) {
  return [
    ["run", "run_now", false, !row.has_task],
    ...(row.editable ? [["edit", "edit", false, false]] : []),
    ["editor", "open_editor", false, false],
    ["delete", "delete", true, false],
  ].map(([action, label, danger, disabled]) => ({ action, label, danger, disabled }));
}

/** The status chip of a task row: { kind: ok|bad|running|never, text }. */
export function statusChip(row, s, lang) {
  if (!row.last_status) return { kind: "never", text: s.never_run };
  const label = s[`status_${row.last_status}`] || row.last_status;
  const when = row.last_run ? new Date(row.last_run * 1000).toLocaleString(lang || undefined, { dateStyle: "short", timeStyle: "short" }) : "";
  const kind = row.last_status === "ok" ? "ok" : row.last_status === "running" ? "running" : "bad";
  return { kind, text: `${label}${when ? ` · ${when}` : ""}` };
}

/** True when a key event comes from an open menu or list inside the form (Escape closes that, not the form). */
function eventInOpenPopup(event) {
  if (eventInOpenHaSelect(event)) return true;
  const path = typeof event?.composedPath === "function" ? event.composedPath() : [];
  return path.some((node) => node && node.nodeType === 1 && (node.opened === true || (node.open === true && /dropdown|menu|combo|picker/.test(node.localName || ""))));
}

/**
 * mountTasksPage(el, { hass, lang, apiFetch, openPath, openChat, confirm, ensureHa })
 * confirm(title, text, label) resolves true to go ahead (chat.js passes its askConfirm dialog).
 * ensureHa(names) loads HA's lazy components (chat.js ensureHaComponents): ha-form and its
 * selectors, ha-button, ha-switch, ha-dropdown. Without them the page keeps native controls.
 * Returns { load, el }.
 */
export function mountTasksPage(el, options) {
  const s = taskStrings(options.lang);
  const days = weekdayNames(options.lang);
  const longDays = weekdayNames(options.lang, "long");
  const hass = () => options.hass();
  let state = { tasks: [], agents: [], notify: [] };
  // undefined: no form open; null: the "new task" form at the top; a row: that task's card is the form.
  let editing = undefined;
  let highlightTimer = 0;
  // Bumped per openForm: a late upgrade only touches the form it was meant for.
  let formSeq = 0;
  // The ha-form while it is the form's body (null: native fields); its data and whether the user typed yet.
  let haForm = null;
  let haData = null;
  let touched = false;
  let haRequested = false;

  el.innerHTML = `
    <div class="tasks-bar"><h1>${esc(s.tasks)}</h1></div>
    <div class="tasks-body">
      <p class="tasks-intro">${esc(s.tasks_intro)}</p>
      <div class="tasks-actions"><button type="button" class="tasks-btn primary tasks-new">${esc(s.tasks_new)}</button></div>
      <p class="tasks-note" role="status" hidden></p>
      <div class="tasks-form-slot"></div>
      <div class="tasks-list" role="list"></div>
    </div>`;
  const listEl = el.querySelector(".tasks-list");
  const slotEl = el.querySelector(".tasks-form-slot");
  let newBtn = el.querySelector(".tasks-new");
  const actionsEl = el.querySelector(".tasks-actions");
  const noteEl = el.querySelector(".tasks-note");
  // One form for the whole page; it moves to the top (new task) or into the edited task's card.
  const formEl = document.createElement("form");
  formEl.className = "tasks-form";
  formEl.hidden = true;
  formEl.setAttribute("aria-labelledby", "ai-task-form-title");
  const reducedMotion = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  const isOpen = () => editing !== undefined;
  const cardById = (id) => {
    const i = taskIndexById(state.tasks, id);
    return i < 0 ? null : listEl.querySelector(`.task-card[data-i="${i}"]`);
  };

  function note(text, bad = false) {
    noteEl.hidden = !text;
    noteEl.textContent = text || "";
    noteEl.classList.toggle("bad", Boolean(bad));
  }

  // HA's button where it is defined: appearance accent (primary), filled (secondary), plain (text).
  function button(label, className, appearance = "plain", variant = "brand", type = "button") {
    if (defined("ha-button")) {
      return `<ha-button class="${className}" appearance="${appearance}" variant="${variant}" data-type="${type}">${esc(label)}</ha-button>`;
    }
    const kind = appearance === "accent" ? " primary" : variant === "danger" ? " danger" : "";
    return `<button type="${type}" class="tasks-btn${kind} ${className}">${esc(label)}</button>`;
  }

  // Once HA's components are there: the New task button and the list use them, an untouched native form becomes an ha-form.
  function requestHa() {
    if (haRequested || typeof customElements === "undefined") return;
    haRequested = true;
    options.ensureHa?.(TASK_HA_COMPONENTS);
    const wanted = ["ha-button", "ha-dropdown", "ha-icon-button", "ha-switch"];
    Promise.all(wanted.map((name) => customElements.whenDefined(name))).then(() => {
      upgradeNewButton();
      renderList();
    });
    customElements.whenDefined("ha-form").then(() => {
      if (isOpen() && !haForm && !touched) {
        const seq = formSeq;
        const data = nativeData();
        if (seq === formSeq) mountHaForm(data);
      }
    });
  }

  function upgradeNewButton() {
    if (!defined("ha-button") || newBtn.localName === "ha-button") return;
    const ha = document.createElement("ha-button");
    ha.className = "tasks-new";
    ha.setAttribute("appearance", "accent");
    ha.setAttribute("variant", "brand");
    const plus = document.createElement("ha-icon");
    plus.setAttribute("slot", "start");
    plus.setAttribute("icon", "mdi:plus");
    ha.append(plus, document.createTextNode(s.tasks_new));
    newBtn.replaceWith(ha);
    newBtn = ha;
  }

  async function load() {
    // Starts loading HA's form and buttons early, so the form opens with them.
    if (!haSelectReady()) options.ensureHa?.(["ha-select"]);
    requestHa();
    const response = await options.apiFetch(API, { headers: { Accept: "application/json" } });
    if (!response?.ok) {
      note(s.load_failed, true);
      return;
    }
    state = await response.json();
    renderList();
  }

  function renderList() {
    // Re-rendering replaces the cards; the form node survives and goes back where it was.
    if (formEl.parentNode && formEl.parentNode !== slotEl) formEl.remove();
    if (!state.tasks.length) {
      listEl.innerHTML = `<p class="tasks-empty">${esc(s.tasks_empty)}</p>`;
    } else {
      listEl.innerHTML = renderCards();
      bindRows();
    }
    placeForm();
  }

  const haRows = () => defined("ha-switch") && defined("ha-dropdown") && defined("ha-icon-button");

  function renderCards() {
    const ha = haRows();
    return state.tasks
      .map((row, i) => {
        const chip = statusChip(row, s, options.lang);
        const toggle = ha
          ? `<ha-switch class="task-enabled" aria-label="${esc(row.enabled ? s.enabled : s.paused)}"></ha-switch>`
          : `<label class="task-toggle" title="${esc(row.enabled ? s.enabled : s.paused)}">
              <input type="checkbox" class="task-enabled" aria-label="${esc(row.name)}" ${row.enabled ? "checked" : ""} ${row.available ? "" : "disabled"}>
            </label>`;
        const chat = row.chat_id
          ? ha
            ? `<ha-icon-button class="task-chat" label="${esc(s.open_chat)}"><ha-icon icon="mdi:message-text-outline"></ha-icon></ha-icon-button>`
            : `<button type="button" class="tasks-btn task-chat">${esc(s.open_chat)}</button>`
          : "";
        const items = taskMenuItems(row);
        const menu = ha
          ? `<ha-dropdown class="task-menu" placement="bottom-end">
              <ha-icon-button slot="trigger" class="task-more" label="${esc(s.task_actions)}" aria-haspopup="menu"><ha-icon icon="mdi:dots-vertical"></ha-icon></ha-icon-button>
              ${items.map((item) => `<ha-dropdown-item value="${item.action}"${item.danger ? ' variant="danger"' : ""}${item.disabled ? " disabled" : ""}>${esc(s[item.label])}</ha-dropdown-item>`).join("")}
            </ha-dropdown>`
          : `<div class="task-buttons">${items
              .map((item) => `<button type="button" class="tasks-btn task-${item.action}${item.danger ? " danger" : ""}" ${item.disabled ? "disabled" : ""}>${esc(s[item.label])}</button>`)
              .join("")}</div>`;
        return `
        <div class="task-card${ha ? " ha" : ""}" role="listitem" data-i="${i}">
          <div class="task-view">
            <div class="task-row">
              <div class="task-switch">${toggle}</div>
              <div class="task-main">
                <div class="task-name">${esc(row.name)}</div>
                <div class="task-secondary">${esc(scheduleText(row.schedule, s, days))}</div>
                <div class="task-chips">
                  ${row.enabled ? "" : `<span class="task-chip paused">${esc(s.paused)}</span>`}
                  <span class="task-chip task-status ${chip.kind}" title="${esc(row.last_error || "")}">${esc(s.last_run)}: ${esc(chip.text)}</span>
                </div>
              </div>
              <div class="task-row-actions">${chat}${ha ? menu : ""}</div>
            </div>
            ${row.editable ? "" : `<p class="task-hint">${esc(s.not_parsable)}</p>`}
            ${row.last_error && chip.kind === "bad" ? `<p class="task-hint bad">${esc(row.last_error)}</p>` : ""}
            ${ha ? "" : menu}
          </div>
        </div>`;
      })
      .join("");
  }

  // ha-switch and ha-dropdown get their state and listeners per row (their events do not all bubble).
  function bindRows() {
    listEl.querySelectorAll(".task-card").forEach((card) => {
      const row = state.tasks[Number(card.dataset.i)];
      if (!row) return;
      const toggle = card.querySelector("ha-switch.task-enabled");
      if (toggle) {
        toggle.checked = Boolean(row.enabled);
        toggle.disabled = !row.available;
        toggle.addEventListener("change", () => setEnabled(row, Boolean(toggle.checked)));
      }
      const menu = card.querySelector("ha-dropdown.task-menu");
      if (menu) {
        const more = menu.querySelector(".task-more");
        menu.addEventListener("wa-show", () => more?.setAttribute("aria-expanded", "true"));
        menu.addEventListener("wa-hide", () => more?.setAttribute("aria-expanded", "false"));
        menu.addEventListener("wa-select", (event) => {
          const action = event.detail?.item?.value;
          if (action) runAction(row, action);
        });
      }
    });
  }

  // Puts the form where `editing` says: top slot, inside the edited card (its view hidden), or closed.
  function placeForm() {
    const place = formPlace(editing, state.tasks);
    listEl.querySelectorAll(".task-card.editing").forEach((card) => {
      card.classList.remove("editing");
      card.querySelector(".task-view").hidden = false;
    });
    if (place === "closed") {
      editing = undefined;
      haForm = null;
      formEl.hidden = true;
      formEl.remove();
    } else if (place === "top") {
      slotEl.append(formEl);
      formEl.hidden = false;
    } else {
      editing = state.tasks[taskIndexById(state.tasks, editing.id)];
      const card = cardById(editing.id);
      card.classList.add("editing");
      card.querySelector(".task-view").hidden = true;
      card.append(formEl);
      formEl.hidden = false;
    }
    actionsEl.hidden = isOpen();
  }

  function option(value, label, current) {
    return `<option value="${esc(value)}" ${String(current ?? "") === String(value) ? "selected" : ""}>${esc(label)}</option>`;
  }

  function openForm(row = null) {
    // Only one form: opening another edit (or a new task) drops the one that is open.
    note("");
    editing = row;
    touched = false;
    haForm = null;
    const seq = ++formSeq;
    formEl.innerHTML = `
      <h2 class="tasks-form-title" id="ai-task-form-title">${esc(formHeading(row, s))}</h2>
      <p class="tasks-form-note bad" role="alert" hidden></p>
      <div class="task-fields"></div>
      <div class="task-buttons task-form-buttons">
        ${button(s.cancel, "task-cancel", "plain")}
        <span class="task-buttons-spacer"></span>
        ${button(s.save_open_editor, "task-save-editor", "filled")}
        ${button(s.save, "task-save", "accent", "brand", "submit")}
      </div>`;
    placeForm();
    if (defined("ha-form")) {
      mountHaForm(taskFormData(row));
    } else {
      renderNativeFields(row);
      upgradeSelects(seq);
      requestHa();
    }
    formEl.scrollIntoView?.({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" });
    focusFirst();
  }

  function focusFirst() {
    if (haForm) {
      // ha-form renders on the next frame; then its first field takes focus.
      Promise.resolve(haForm.updateComplete).then(() => haForm?.focus?.());
      return;
    }
    formEl.querySelector("input[name=name]")?.focus({ preventScroll: true });
  }

  // --- ha-form body ---

  function mountHaForm(data) {
    const fields = formEl.querySelector(".task-fields");
    if (!fields) return;
    haData = data;
    const form = document.createElement("ha-form");
    form.className = "task-ha-form";
    form.hass = hass();
    form.computeLabel = (schema) => (FIELD_LABELS[schema.name] ? s[FIELD_LABELS[schema.name]] : "");
    form.computeHelper = (schema) => (fieldHelperKey(schema) ? s[fieldHelperKey(schema)] : undefined);
    form.computeError = (error) => error;
    form.addEventListener("value-changed", (event) => {
      if (event.target !== form) return;
      event.stopPropagation();
      touched = true;
      const before = haData;
      haData = { ...haData, ...(event.detail?.value || {}) };
      if (form.error && Object.keys(form.error).length) form.error = pickErrors(taskFormErrors(haData, s), form.error);
      form.data = haData;
      if (before.kind !== haData.kind || before.target !== haData.target || before.agent !== haData.agent) form.schema = schemaFor(haData);
    });
    form.schema = schemaFor(haData);
    form.data = haData;
    fields.replaceChildren(form);
    formEl.classList.add("ha");
    haForm = form;
  }

  // Shown errors stay only while still wrong (a fixed field loses its error at once).
  function pickErrors(now, shown) {
    return Object.fromEntries(Object.entries(now).filter(([name]) => name in shown));
  }

  function schemaFor(data) {
    return taskFormSchema(data, s, {
      agents: state.agents,
      default_web: state.default_web,
      default_efforts: state.default_efforts,
      notify: state.notify,
      days: longDays,
    });
  }

  // --- native body (no ha-form: older HA or its chunk did not load) ---

  function renderNativeFields(row) {
    formEl.classList.remove("ha");
    const sched = row?.schedule?.kind ? row.schedule : { kind: "daily", time: "07:00" };
    const target = row?.target || "chat";
    const kind = sched.kind;
    formEl.querySelector(".task-fields").innerHTML = `
      <label>${esc(s.task_name)}<input name="name" required maxlength="120" value="${esc(row?.task_name || row?.name || "")}"></label>
      <label>${esc(s.task_prompt)}<textarea name="prompt" rows="6" required>${esc(row?.prompt || "")}</textarea>
        <small>${esc(s.task_prompt_hint)}</small></label>
      <fieldset class="task-schedule"><legend>${esc(s.task_schedule)}</legend>
        <select name="kind" id="ai-task-kind" aria-label="${esc(s.task_schedule)}">
          ${option("daily", s.sched_daily, kind)}${option("weekly", s.sched_weekly, kind)}${option("interval", s.sched_interval, kind)}${option("custom", s.sched_custom, kind)}
        </select>
        <label class="sched-time">${esc(s.task_time)}<input type="time" name="time" value="${esc(sched.time || "07:00")}"></label>
        <div class="sched-days">${WEEKDAYS.map((day) => `<label><input type="checkbox" name="day" value="${day}" ${(sched.weekdays || []).includes(day) ? "checked" : ""}>${esc(days[day])}</label>`).join("")}</div>
        <div class="sched-every"><label for="ai-task-every">${esc(s.task_every)}</label><input type="number" id="ai-task-every" name="every" min="1" max="59" value="${esc(sched.every || 1)}">
          <select name="unit" id="ai-task-unit" aria-label="${esc(s.task_every)}">${option("minutes", s.unit_minutes, sched.unit)}${option("hours", s.unit_hours, sched.unit || "hours")}</select></div>
      </fieldset>
      <div class="task-field task-select"><label for="ai-task-agent">${esc(s.task_agent)}</label><select name="agent" id="ai-task-agent">${option("", s.task_agent_default, row?.agent || "")}${state.agents.map((agent) => option(agent.id, agent.label, row?.agent || "")).join("")}</select></div>
      <div class="task-field task-select task-effort"><label for="ai-task-effort">${esc(s.task_effort)}</label><select name="effort" id="ai-task-effort">${option("", s.task_effort_default, row?.effort || "")}${TASK_EFFORT_LEVELS.map((level) => option(level, s[`effort_${level}`] || level, row?.effort || "")).join("")}</select></div>
      <div class="task-field task-select"><label for="ai-task-target">${esc(s.task_target)}</label><select name="target" id="ai-task-target">${option("chat", s.target_chat, target)}${option("push", s.target_push, target)}${option("both", s.target_both, target)}</select></div>
      <label class="task-notify">${esc(s.task_notify)}<input name="notify" list="ai-task-notify" value="${esc(row?.notify || "")}">
        <datalist id="ai-task-notify">${state.notify.map((item) => `<option value="${esc(item.id)}">${esc(item.label)}</option>`).join("")}</datalist></label>
      <label class="task-check"><input type="checkbox" name="allow_web" ${row?.allow_web !== false ? "checked" : ""}>${esc(s.task_allow_web)}</label>
      <small class="task-web-hint">${esc(s.task_allow_web_hint)}</small>
      <label class="task-check"><input type="checkbox" name="allow_changes" ${row?.allow_changes ? "checked" : ""}>${esc(s.task_allow_changes)}</label>
      <small>${esc(s.task_allow_changes_hint)}</small>`;
    syncForm();
  }

  // Native selects become HA's ha-select (outlined field, anchored menu) once it is defined; the
  // hidden native select keeps the value, so readForm, syncForm and validation stay as they are.
  function upgradeSelects(seq) {
    if (!haSelectReady()) {
      if (typeof customElements === "undefined") return;
      options.ensureHa?.(["ha-select"]);
      customElements.whenDefined("ha-select").then(() => {
        // An old ha-select without the options API stays native (no retry loop).
        if (seq === formSeq && !formEl.hidden && !haForm && haSelectReady()) upgradeSelects(seq);
      });
      return;
    }
    for (const spec of TASK_SELECTS) {
      const select = formEl.querySelector(`select[name=${spec.name}]`);
      if (!select) continue;
      const label = spec.label ? s[spec.label] : "";
      upgradeSelect(select, {
        label,
        ariaLabel: spec.aria ? s[spec.aria] : "",
        className: `task-ha-select task-ha-${spec.name}`,
        hide: label ? [...(select.labels || [])] : [],
      });
    }
  }

  function syncForm() {
    if (haForm) return;
    const kind = formEl.querySelector("select[name=kind]")?.value;
    const part = (selector) => formEl.querySelector(selector) || {};
    part(".sched-time").hidden = !(kind === "daily" || kind === "weekly");
    part(".sched-days").hidden = kind !== "weekly";
    part(".sched-every").hidden = kind !== "interval";
    part(".task-notify").hidden = formEl.querySelector("select[name=target]")?.value === "chat";
    const webOk = agentWebAllowed(formEl.querySelector("select[name=agent]")?.value || "", state);
    part("input[name=allow_web]").disabled = !webOk;
    part(".task-web-hint").textContent = webOk ? s.task_allow_web_hint : s.task_allow_web_off;
    const agentNow = formEl.querySelector("select[name=agent]")?.value || "";
    const effortNow = formEl.querySelector("select[name=effort]")?.value || "";
    part(".task-effort").hidden = !taskEffortLevels(agentNow, state, effortNow).length;
  }

  // The native form's values in ha-form shape (to carry typed text over when ha-form arrives late).
  function nativeData() {
    const form = readNative();
    const sched = form.schedule;
    return taskFormData({ ...editing, task_name: form.name, name: form.name, prompt: form.prompt, schedule: sched.kind === "custom" ? editing?.schedule : sched, agent: form.agent, effort: form.effort, target: form.target, notify: form.notify, allow_changes: form.allow_changes, allow_web: form.allow_web });
  }

  function readNative() {
    const value = (name) => formEl.querySelector(`[name=${name}]`)?.value ?? "";
    const kind = value("kind") || "daily";
    const schedule = { kind };
    if (kind === "daily" || kind === "weekly") schedule.time = value("time");
    if (kind === "weekly") schedule.weekdays = [...formEl.querySelectorAll("input[name=day]:checked")].map((box) => box.value);
    if (kind === "interval") Object.assign(schedule, { every: Number(value("every")), unit: value("unit") });
    if (kind === "custom" && !editing) Object.assign(schedule, { kind: "daily", time: value("time") || "07:00" });
    return {
      name: value("name").trim(),
      prompt: value("prompt").trim(),
      schedule,
      agent: value("agent"),
      effort: value("effort"),
      target: value("target"),
      notify: value("notify").trim(),
      allow_changes: Boolean(formEl.querySelector("input[name=allow_changes]")?.checked),
      allow_web: formEl.querySelector("input[name=allow_web]")?.checked !== false,
    };
  }

  function readForm() {
    return haForm ? formFromData(haData, editing) : readNative();
  }

  /** True when the form can go: ha-form marks its wrong fields, the native form asks the browser. */
  function validForm() {
    if (!haForm) return formEl.reportValidity();
    const errors = taskFormErrors(haData, s);
    haForm.error = errors;
    if (!Object.keys(errors).length) return true;
    formError(s.field_required);
    return false;
  }

  // Closes the form and restores the card. With refocus, focus goes back to where the form came from.
  function closeForm(refocus = false) {
    const id = editing?.id;
    editing = undefined;
    placeForm();
    if (!refocus) return;
    const target = id ? cardById(id)?.querySelector(".task-more, .task-edit") : newBtn;
    target?.focus();
  }

  function formError(text) {
    const box = formEl.querySelector(".tasks-form-note");
    if (!box) return note(text, true);
    box.hidden = !text;
    box.textContent = text || "";
  }

  function highlight(id) {
    const card = cardById(id);
    if (!card) return;
    card.scrollIntoView?.({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" });
    listEl.querySelectorAll(".task-card.task-saved").forEach((other) => other.classList.remove("task-saved"));
    card.classList.add("task-saved");
    window.clearTimeout(highlightTimer);
    highlightTimer = window.setTimeout(() => card.classList.remove("task-saved"), 2000);
    card.querySelector(".task-more, .task-edit, .task-run")?.focus({ preventScroll: true });
  }

  let saving = false;
  const formButtons = () => formEl.querySelectorAll(".task-form-buttons button, .task-form-buttons ha-button");

  async function save(openEditor = false) {
    if (saving) return;
    formError("");
    if (!validForm()) return;
    saving = true;
    formButtons().forEach((btn) => (btn.disabled = true));
    try {
      await saveNow(openEditor);
    } finally {
      saving = false;
      formButtons().forEach((btn) => (btn.disabled = false));
    }
  }

  async function saveNow(openEditor) {
    note("");
    formError("");
    const form = readForm();
    const kindNow = haForm ? haData.kind : formEl.querySelector("select[name=kind]")?.value;
    // "Advanced": save what the page can, then the automation editor takes over.
    const wantsEditor = openEditor || kindNow === "custom";
    if (form.schedule.kind === "custom" && editing) form.schedule = { kind: "custom" };
    const built = await options.apiFetch(`${API}/build`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: editing?.id || "", form }),
    });
    const body = built ? await built.json().catch(() => ({})) : {};
    if (!built?.ok) {
      formError(body.error || s.load_failed);
      return;
    }
    try {
      // The automation editor's own save: validates, writes automations.yaml, reloads this automation.
      await hass().callApi("POST", `config/automation/config/${encodeURIComponent(body.id)}`, body.config);
    } catch (err) {
      formError(err?.body?.message || err?.message || String(err));
      return;
    }
    await options.apiFetch(`${API}/${encodeURIComponent(body.id)}/label`, { method: "POST" });
    closeForm();
    note(s.saved);
    if (wantsEditor) {
      options.openPath(`/config/automation/edit/${encodeURIComponent(body.id)}`);
      return;
    }
    await load();
    highlight(body.id);
  }

  formEl.addEventListener("change", (event) => {
    touched = true;
    if (!event.target.closest?.("ha-form")) syncForm();
  });
  formEl.addEventListener("input", () => {
    touched = true;
  });
  formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    save(false);
  });
  formEl.addEventListener("click", (event) => {
    if (event.target.closest(".task-cancel")) {
      closeForm(true);
    } else if (event.target.closest(".task-save-editor")) {
      save(true);
    } else if (event.target.closest("ha-button.task-save")) {
      // ha-button does not submit the light-DOM form.
      save(false);
    }
  });
  formEl.addEventListener("keydown", (event) => {
    // Escape in an open HA dropdown or list closes that only, not the form.
    if (event.key === "Escape" && !event.defaultPrevented && !eventInOpenPopup(event)) {
      event.preventDefault();
      closeForm(true);
    }
  });
  el.addEventListener("click", (event) => {
    if (event.target.closest?.(".tasks-new")) openForm(null);
  });

  async function setEnabled(row, on) {
    await hass().callService("automation", on ? "turn_on" : "turn_off", { entity_id: row.entity_id });
    window.setTimeout(load, 400);
  }

  async function runAction(row, action) {
    if (action === "run") {
      // Runs the automation's actions now; the agent task runs in the background.
      await hass().callService("automation", "trigger", { entity_id: row.entity_id, skip_condition: true });
      note(s.run_started);
      window.setTimeout(load, 1500);
    } else if (action === "chat") {
      options.openChat(row.chat_id);
    } else if (action === "edit") {
      openForm(row);
    } else if (action === "editor") {
      options.openPath(`/config/automation/edit/${encodeURIComponent(row.id)}`);
    } else if (action === "delete") {
      // The sidebar's chat-delete confirm (chat.js askConfirm): X and heading, one sentence, a red Delete.
      if (!(await options.confirm(s.delete_title, deleteText(row, s), s.delete))) return;
      try {
        await hass().callApi("DELETE", `config/automation/config/${encodeURIComponent(row.id)}`);
      } catch (err) {
        note(err?.body?.message || err?.message || String(err), true);
        return;
      }
      await load();
    }
  }

  listEl.addEventListener("change", (event) => {
    if (event.target.closest(".tasks-form")) return;
    const box = event.target.closest("input.task-enabled");
    if (!box) return;
    const row = state.tasks[Number(box.closest(".task-card")?.dataset.i)];
    if (row) setEnabled(row, box.checked);
  });

  listEl.addEventListener("click", (event) => {
    if (event.target.closest(".tasks-form") || event.target.closest("ha-dropdown")) return;
    const card = event.target.closest(".task-card");
    const row = card ? state.tasks[Number(card.dataset.i)] : null;
    if (!row) return;
    const hit = event.target.closest(".task-run, .task-chat, .task-edit, .task-editor, .task-delete");
    if (!hit || hit.disabled) return;
    runAction(row, [...hit.classList].find((name) => name.startsWith("task-") && name !== "tasks-btn").slice(5));
  });

  return { load, el };
}
