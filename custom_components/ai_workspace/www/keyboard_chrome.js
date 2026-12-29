/**
 * Is the on-screen keyboard up? Decides when the panel drops the bottom safe-area inset.
 *
 * Since 1.6.7b2 the panel handles the safe area itself (handle_safe_area): the panel's height cap
 * and ha-top-app-bar-fixed both use --safe-area-inset-bottom. On Android the Companion app changes
 * that inset when the keyboard opens or closes, in a different frame than the viewport resize, so
 * the composer moved in several steps. While the keyboard is up the inset is 0 (the keyboard covers
 * the gesture bar); it is switched in the same animation frame as the keyboard offset.
 *
 * Pure helper (no DOM), testable in node:
 *   createKeyboardChrome() -> { update({ height, width, focused }) -> boolean, reset() }
 * Enter: the composer is focused and the visible height is clearly below the full height seen at
 * this width. Leave: only once the visible height is back (blur alone does not restore the inset
 * while the keyboard still slides down, that would be an extra step).
 */

/** Height loss that counts as a keyboard (the mobile address bar is ~56px). */
export const KEYBOARD_MIN_PX = 120;

export function createKeyboardChrome() {
  let base = 0;
  let baseWidth = 0;
  let shown = false;
  return {
    update({ height, width, focused }) {
      const h = Math.round(Number(height) || 0);
      const w = Math.round(Number(width) || 0);
      if (!h) return shown;
      // A new width (rotation, split screen) starts a new full height.
      if (w !== baseWidth) {
        baseWidth = w;
        base = h;
        shown = false;
      }
      if (h > base) base = h;
      const shrunk = base - h >= KEYBOARD_MIN_PX;
      if (!shown) shown = Boolean(focused) && shrunk;
      else if (!shrunk) shown = false;
      return shown;
    },
    reset() {
      base = 0;
      baseWidth = 0;
      shown = false;
    },
    get shown() {
      return shown;
    },
  };
}
