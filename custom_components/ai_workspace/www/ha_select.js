// Home Assistant's own dropdown (ha-select) in place of a native <select>.
//
// The native <select> stays in the DOM, hidden, and remains the source of truth: forms read its
// value, `change` listeners keep working, and without ha-select (older HA, chunk not loaded) the
// page simply shows the native control. ha-select (HA 2025.12+: ha-picker-field + ha-dropdown)
// takes `options`, `value`, `label`, `required`, `disabled` and fires `selected` ({ value }).

// ha-select treats "" as "nothing selected"; an option with an empty value gets this stand-in.
export const EMPTY_VALUE = "__ai_workspace_empty__";

export const toHaValue = (value) => (value === "" || value == null ? EMPTY_VALUE : String(value));
export const fromHaValue = (value) => (value === EMPTY_VALUE ? "" : value == null ? undefined : String(value));

/** The select's <option>s as ha-select options. */
export function haOptions(select) {
  return [...(select?.options || [])].map((opt) => ({
    value: toHaValue(opt.value),
    label: String(opt.label || opt.textContent || opt.value || ""),
    ...(opt.disabled ? { disabled: true } : {}),
  }));
}

/** True when HA's current ha-select (with the `options` API) is defined. */
export function haSelectReady() {
  if (typeof customElements === "undefined" || !customElements.get("ha-select")) return false;
  return "options" in document.createElement("ha-select");
}

/** True while an ha-select's menu is open (Escape then closes the menu, not the form around it). */
export function haSelectOpen(node) {
  if (!node || node.localName !== "ha-select") return false;
  if (node._opened) return true;
  return Boolean(node.shadowRoot?.querySelector("ha-dropdown, wa-dropdown")?.open);
}

/** True when a key event comes from inside an open ha-select. */
export function eventInOpenHaSelect(event) {
  const path = typeof event?.composedPath === "function" ? event.composedPath() : [];
  return path.some((node) => haSelectOpen(node));
}

/**
 * Puts an ha-select next to `select` and hides the native one. Picking in the ha-select sets the
 * native value and fires a bubbling `change` (and `input`) on it. `hide` are elements that only
 * labelled the native control (the floating label replaces them). Returns the ha-select, or null
 * when ha-select is not available or the select is already upgraded.
 */
export function upgradeSelect(select, { label = "", ariaLabel = "", className = "", hide = [] } = {}) {
  if (!select || select.dataset.haSelect || !haSelectReady()) return null;
  const ha = document.createElement("ha-select");
  ha.className = `ha-select-field ${className}`.trim();
  if (label) ha.label = label;
  if (ariaLabel || !label) ha.setAttribute("aria-label", ariaLabel || label || select.getAttribute("aria-label") || "");
  ha.options = haOptions(select);
  ha.value = toHaValue(select.value);
  ha.required = Boolean(select.required);
  ha.disabled = Boolean(select.disabled);
  ha.addEventListener("selected", (event) => {
    const value = fromHaValue(event.detail?.value);
    if (value === undefined) {
      ha.value = toHaValue(select.value);
      return;
    }
    if (value === select.value) return;
    select.value = value;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  select.dataset.haSelect = "1";
  select.hidden = true;
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  for (const el of hide) if (el) el.hidden = true;
  select.after(ha);
  return ha;
}
