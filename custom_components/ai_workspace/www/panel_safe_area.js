/**
 * Does Home Assistant already pad the panel's container by the top safe-area inset?
 *
 * Home Assistant 2026.8+ pads every custom panel (ha-panel-custom) by the safe-area insets unless it
 * is registered with handle_safe_area. The panel keeps that (bottom exactly like 1.6.6), but its
 * toolbar, ha-top-app-bar-fixed, pads the top inset again, which left an empty band below the status
 * bar on phones. When the container already pads the top, panel.js sets --safe-area-inset-top to 0
 * for the toolbar only. Older Home Assistant does not pad, so the toolbar keeps the inset there.
 *
 * Pure helper (no globals), testable in node:
 *   containerPadsTop(container, getStyle) -> boolean
 */
export function containerPadsTop(container, getStyle) {
  if (!container) return false;
  // HA sets it inline: padding-top: var(--safe-area-inset-top). Counts even while the inset is still 0.
  const inline = String(container.style?.paddingTop || "");
  if (/safe-area-inset-top/.test(inline)) return true;
  let computed = "";
  try {
    computed = getStyle ? String(getStyle(container)?.paddingTop || "") : "";
  } catch (_err) {
    computed = "";
  }
  return (parseFloat(computed) || 0) > 0;
}
