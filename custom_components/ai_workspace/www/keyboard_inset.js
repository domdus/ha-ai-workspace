/**
 * How far the composer has to rise above an on-screen keyboard that only shrinks the visual viewport.
 *
 * Two kinds of phone keyboards reach the panel:
 * - The page itself gets smaller (Android Companion app 2026.11/12 resizes the WebView per animation
 *   frame; desktop-class browsers with resizes-content). The panel is height: 100% of that area and the
 *   composer is sticky at its bottom, so it follows the layout with no script at all. The gap below is 0.
 * - Only the visual viewport shrinks (Android System WebView 139+ without a host resize, Chrome's
 *   default resizes-visual, iOS). Then the gap between the chat's bottom edge and the visible bottom is
 *   the keyboard part that covers the chat, and the composer is lifted by exactly that.
 *
 * Applied synchronously in the visualViewport "resize" handler (which runs before the frame is painted),
 * with no throttling, no minimum step and no timers, so the composer moves in the same frame as the
 * viewport. Measured from the chat's own bottom edge, so a bottom safe-area padding below the chat
 * (gesture bar, hidden behind the keyboard anyway) is never counted twice.
 *
 *   keyboardInset({ chatBottom, viewportHeight, focused, open }) -> { inset, open }
 *     chatBottom      chat element's getBoundingClientRect().bottom (layout px)
 *     viewportHeight  visualViewport.height (layout px), or null without visualViewport
 *     focused         the composer field has focus (only then a keyboard belongs to the composer)
 *     open            the previous result's `open`
 */

/** A smaller gap is no keyboard (rounding, a browser toolbar); once open, the composer follows to 0. */
export const KEYBOARD_OPEN_PX = 80;

export function keyboardInset({ chatBottom, viewportHeight, focused, open }) {
  if (!focused || viewportHeight == null || !Number.isFinite(viewportHeight)) return { inset: 0, open: false };
  const gap = Math.max(0, Math.round((Number(chatBottom) || 0) - viewportHeight));
  if (!open && gap <= KEYBOARD_OPEN_PX) return { inset: 0, open: false };
  // Open: follow every value down to 0 (no jump when the gap passes the threshold while closing).
  if (gap <= 0) return { inset: 0, open: false };
  return { inset: gap, open: true };
}
