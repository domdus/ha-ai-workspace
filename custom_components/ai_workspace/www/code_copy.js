/**
 * Copy button on every fenced code block of a rendered reply (like GitHub / ChatGPT).
 *
 * The reply text lives in `<ha-markdown>`: its shadow root holds `<ha-markdown-element>`, which
 * renders the HTML into its own light DOM (older HA: into a shadow root of its own). Chat CSS
 * does not reach in there, so the button styles go in as an adopted stylesheet, and one
 * MutationObserver per reply re-adds the buttons whenever HA re-renders (streaming, chat load,
 * swipe preview, HA's render cache). Decorating is idempotent: a block that already has its
 * button (e.g. HTML restored from HA's cache with our wrapper in it) gets no second one.
 *
 * Inline code (`…`) is deliberately not copyable by tap: it often sits inside links and in
 * running text, where a tap must follow the link and a long press must select text.
 */

const WRAP = "aiw-code-block";
const BTN = "aiw-code-copy";
const DONE_MS = 1600;

/** The raw text of a code block: exactly the fenced content, without the trailing newline
 * marked adds after the last line (no language label, no line numbers; whitespace kept). */
export function codeBlockText(pre) {
  const code = pre?.querySelector?.(":scope > code") || pre;
  const text = String(code?.textContent ?? "");
  return text.endsWith("\n") ? text.slice(0, -1) : text;
}

let sheet;

const CSS = `
.${WRAP}{position:relative}
.${BTN}{
  position:absolute;top:6px;inset-inline-end:6px;z-index:1;
  display:inline-flex;align-items:center;gap:4px;
  min-width:28px;height:28px;padding:0 6px;margin:0;box-sizing:border-box;
  border:1px solid var(--divider-color,rgba(127,127,127,.3));border-radius:var(--ha-border-radius-md,8px);
  background:var(--aiw-code-copy-bg,var(--card-background-color,var(--ha-card-background,#fff)));
  color:var(--secondary-text-color,#727272);
  font:inherit;font-size:12px;line-height:1;cursor:pointer;
  opacity:.85;transition:opacity 120ms ease,color 120ms ease;
  -webkit-tap-highlight-color:transparent;-webkit-user-select:none;user-select:none;
}
.${BTN}:hover,.${BTN}:focus-visible,.${BTN}.copied{opacity:1;color:var(--primary-text-color,#212121)}
.${BTN}:focus-visible{outline:2px solid var(--primary-color,#03a9f4);outline-offset:1px}
.${BTN} ha-icon{--mdc-icon-size:16px;display:inline-flex}
.${BTN} .${BTN}-label{display:none;white-space:nowrap}
.${BTN}.copied .${BTN}-label{display:inline}
.${BTN}.copied{color:var(--success-color,#43a047)}
`;

export function codeCopyStyleSheet() {
  if (sheet !== undefined) return sheet;
  sheet = null;
  if (typeof CSSStyleSheet !== "function") return null;
  try {
    const next = new CSSStyleSheet();
    next.replaceSync(CSS);
    sheet = next;
  } catch (_err) {
    sheet = null;
  }
  return sheet;
}

function adopt(root) {
  const css = codeCopyStyleSheet();
  if (!css || !root?.adoptedStyleSheets || root.adoptedStyleSheets.includes(css)) return;
  root.adoptedStyleSheets = [...root.adoptedStyleSheets, css];
}

function setButtonState(btn, copied, labels) {
  btn.classList.toggle("copied", copied);
  const label = copied ? labels.copied : labels.copy;
  btn.setAttribute("aria-label", label);
  btn.title = label;
  btn.querySelector("ha-icon")?.setAttribute("icon", copied ? "mdi:check" : "mdi:content-copy");
  const text = btn.querySelector(`.${BTN}-label`);
  if (text) text.textContent = labels.copied;
}

function makeButton(doc, labels) {
  const btn = doc.createElement("button");
  btn.setAttribute("type", "button");
  btn.className = BTN;
  const icon = doc.createElement("ha-icon");
  icon.setAttribute("icon", "mdi:content-copy");
  const text = doc.createElement("span");
  text.className = `${BTN}-label`;
  btn.append(icon, text);
  setButtonState(btn, false, labels);
  return btn;
}

/** Give every `<pre>` under `root` exactly one copy button. Returns how many were added. */
export function decorateCodeBlocks(root, labels) {
  if (!root?.querySelectorAll) return 0;
  const doc = root.ownerDocument || root;
  let added = 0;
  for (const pre of root.querySelectorAll("pre")) {
    let wrap = pre.parentElement;
    if (!wrap?.classList?.contains(WRAP)) {
      wrap = doc.createElement("div");
      wrap.className = WRAP;
      pre.before(wrap);
      wrap.appendChild(pre);
    }
    const buttons = [...wrap.children].filter((el) => el.classList?.contains(BTN));
    // Restored from HA's render cache: the button is there (perhaps still "copied"); keep one.
    for (const extra of buttons.slice(1)) extra.remove();
    if (buttons[0]) {
      if (buttons[0].classList.contains("copied") && !buttons[0]._aiwTimer) setButtonState(buttons[0], false, labels);
      continue;
    }
    wrap.insertBefore(makeButton(doc, labels), pre);
    added += 1;
  }
  return added;
}

const watched = new WeakSet();

/** Decorate `md`'s code blocks now and after every re-render. `labels()` gives the current
 * {copy, copied} strings, `copy(text)` writes to the clipboard (with the textarea fallback). */
export function watchCodeBlocks(md, labels, copy) {
  if (!md || watched.has(md)) return;
  watched.add(md);
  let tries = 0;
  const attach = () => {
    if (!md.shadowRoot && tries++ < 30) {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(attach);
      return;
    }
    const root = md.shadowRoot || md;
    adopt(md.shadowRoot);
    const run = () => {
      const inner = root.querySelector?.("ha-markdown-element");
      if (inner?.shadowRoot) {
        adopt(inner.shadowRoot);
        decorateCodeBlocks(inner.shadowRoot, labels());
      }
      decorateCodeBlocks(root, labels());
    };
    root.addEventListener("click", (event) => onCopyClick(event, labels, copy));
    run();
    if (typeof MutationObserver !== "function") return;
    // Our own wrapping triggers one more callback, which then finds nothing left to do.
    new MutationObserver(run).observe(root, { subtree: true, childList: true });
  };
  attach();
}

async function onCopyClick(event, labels, copy) {
  const path = typeof event.composedPath === "function" ? event.composedPath() : [event.target];
  const btn = path.find((el) => el?.classList?.contains?.(BTN));
  if (!btn) return;
  event.preventDefault();
  event.stopPropagation();
  const pre = [...(btn.parentElement?.children || [])].find((el) => el.localName === "pre");
  if (!pre) return;
  try {
    await copy(codeBlockText(pre));
  } catch (_err) {
    return;
  }
  const current = labels();
  setButtonState(btn, true, current);
  clearTimeout(btn._aiwTimer);
  btn._aiwTimer = setTimeout(() => {
    btn._aiwTimer = 0;
    setButtonState(btn, false, labels());
  }, DONE_MS);
}
