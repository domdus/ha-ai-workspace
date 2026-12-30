/**
 * Does Home Assistant already pad the panel's container by a safe-area inset (top or bottom)?
 *
 * Home Assistant 2026.8+ pads every custom panel (ha-panel-custom) by the safe-area insets unless it
 * is registered with handle_safe_area. The panel keeps that, but its toolbar, ha-top-app-bar-fixed,
 * pads the same insets again: the top on the bar, the bottom on .top-app-bar-fixed-adjust (the
 * content). That left an empty band below the status bar (fixed in 1.6.8b5) and lifted the composer
 * by the bottom inset twice. On the Android Companion app the bottom inset is also animated to 0
 * while the keyboard opens (out of step with the WebView resize), so a doubled inset made the
 * composer dip and catch up. When the container already pads a side, panel.js sets that side's
 * --safe-area-inset-* to 0 for the toolbar only. Older Home Assistant does not pad, so the toolbar
 * keeps the insets there.
 *
 * Pure helpers (no globals), testable in node:
 *   containerPads(container, side, getStyle) -> boolean   side: "top" | "bottom"
 *   containerPadsTop(container, getStyle)    -> boolean
 */
export function containerPads(container, side, getStyle) {
  if (!container || (side !== "top" && side !== "bottom")) return false;
  const prop = side === "top" ? "paddingTop" : "paddingBottom";
  // HA sets it inline: padding-bottom: var(--safe-area-inset-bottom). Counts even while the inset is 0
  // (keyboard open on Android, or a phone without a gesture bar).
  const inline = String(container.style?.[prop] || "");
  if (inline.includes(`safe-area-inset-${side}`)) return true;
  let computed = "";
  try {
    computed = getStyle ? String(getStyle(container)?.[prop] || "") : "";
  } catch (_err) {
    computed = "";
  }
  return (parseFloat(computed) || 0) > 0;
}

export function containerPadsTop(container, getStyle) {
  return containerPads(container, "top", getStyle);
}
