// The chat's Effort picker (reasoning / thinking effort), next to the agent and model pickers.
//
// The server says which levels each model of an agent takes (GET /models: efforts {model: [levels]},
// "" = the agent's own model) and the agent's own default level (effort_default). "" in a chat is
// Standard: nothing is set, the agent's effort or the engine's and model's default applies. The picker
// is hidden when the option is off, for Home Assistant's own agents and for models without effort.

export const EFFORT_LEVELS = ["minimal", "low", "medium", "high", "xhigh", "max"];
// The value of the Standard entry in the menu (an empty value does not select in ha-dropdown).
export const EFFORT_STANDARD = "default";
const LEGACY = { fast: "low", high_fast: "medium" };

/** A level on the common scale, "" for Standard or anything unknown. */
export function normalizeEffort(value) {
  const text = String(value || "").trim().toLowerCase();
  if (EFFORT_LEVELS.includes(text)) return text;
  return LEGACY[text] || "";
}

/** Levels the model takes, from the /models answer. model "" (or the agent's own) uses the "" entry. */
export function effortLevels(body, model = "") {
  const map = body && typeof body.efforts === "object" && body.efforts ? body.efforts : {};
  const name = String(model || "");
  const raw = name && Array.isArray(map[name]) ? map[name] : name && name !== String(body?.default || "") ? null : map[""];
  if (!Array.isArray(raw)) return [];
  return EFFORT_LEVELS.filter((level) => raw.includes(level));
}

/** The level itself when offered, else the nearest offered one (the lower one on a tie). */
export function clampEffort(level, levels) {
  const want = EFFORT_LEVELS.indexOf(normalizeEffort(level));
  const offered = (levels || []).filter((item) => EFFORT_LEVELS.includes(item));
  if (want < 0 || !offered.length) return "";
  if (offered.includes(EFFORT_LEVELS[want])) return EFFORT_LEVELS[want];
  return [...offered].sort((a, b) => {
    const da = Math.abs(EFFORT_LEVELS.indexOf(a) - want);
    const db = Math.abs(EFFORT_LEVELS.indexOf(b) - want);
    return da - db || EFFORT_LEVELS.indexOf(a) - EFFORT_LEVELS.indexOf(b);
  })[0];
}

/** Whether the picker shows at all. */
export function effortShown({ enabled = true, assist = false, levels = [] } = {}) {
  return Boolean(enabled) && !assist && Array.isArray(levels) && levels.length > 0;
}

/** Name of one level ("" = Standard, with the agent's own level in brackets when it has one). */
export function effortLevelText(level, t, agentDefault = "", levels = []) {
  const value = normalizeEffort(level);
  if (value) return t(`effort_${value}`);
  const own = clampEffort(agentDefault, levels);
  return own ? t("effort_standard_with", { level: t(`effort_${own}`) }) : t("effort_standard");
}

/**
 * What the picker shows for a chat: hidden, the trigger text and the menu entries.
 * chat: the chat's own level ("" = Standard). A level the model does not take shows as the one the
 * turn will use (the nearest one), without changing what the chat keeps.
 */
export function effortView({ enabled = true, assist = false, body = null, model = "", chat = "", t }) {
  const levels = effortLevels(body, model);
  const hidden = !effortShown({ enabled, assist, levels });
  const agentDefault = normalizeEffort(body?.effort_default);
  const picked = clampEffort(chat, levels);
  const current = picked || EFFORT_STANDARD;
  const options = hidden
    ? []
    : [
        { value: EFFORT_STANDARD, text: effortLevelText("", t, agentDefault, levels), selected: current === EFFORT_STANDARD },
        ...levels.map((level) => ({ value: level, text: t(`effort_${level}`), selected: current === level })),
      ];
  const text = hidden ? "" : picked ? t(`effort_${picked}`) : effortLevelText("", t, agentDefault, levels);
  return { hidden, levels, current, text, options };
}

/** The chat's level after a pick in the menu ("" for Standard). */
export function effortFromPick(value) {
  return value === EFFORT_STANDARD ? "" : normalizeEffort(value);
}
