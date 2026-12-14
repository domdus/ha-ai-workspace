// What an approval card shows of the call it allows: the command, the script it reads from
// stdin, nested and decoded commands (agent-worker 0.7.3+). The card data comes from the
// shared elicitation_form.py ("review": a list of blocks); this module turns a block into
// what the card draws. No DOM here, so tests run it in Node.

// Long code shows this many lines first; a button opens the rest.
export const PREVIEW_LINES = 15;

const KINDS = new Set(["command", "script", "data", "nested", "decoded", "code", "binary", "warning", "text"]);

export function codeLines(code) {
  const text = String(code ?? "");
  return text ? text.split("\n").length : 0;
}

// The first lines of a code text, and whether there is more.
export function previewOf(code, limit = PREVIEW_LINES) {
  const lines = String(code ?? "").split("\n");
  if (lines.length <= limit) return { text: lines.join("\n"), cut: false, hidden: 0 };
  return { text: lines.slice(0, limit).join("\n"), cut: true, hidden: lines.length - limit };
}

export function shortSha(sha) {
  const text = String(sha || "").toLowerCase();
  return /^[0-9a-f]{8,64}$/.test(text) ? text.slice(0, 12) : "";
}

// One block as the card draws it: title (i18n key + params, or the worker's own label),
// code with its preview, meta line facts and badges.
export function blockView(block) {
  const kind = KINDS.has(block?.kind) ? block.kind : "code";
  const code = typeof block?.code === "string" ? block.code : "";
  const shown = codeLines(code);
  const total = Math.max(Number(block?.lines) || 0, shown);
  const view = {
    kind,
    label: String(block?.label || ""),
    titleKey: "",
    titleParams: {},
    code,
    preview: previewOf(code),
    lines: total,
    shown,
    // The worker's script holds fewer lines than it has (its message is cut at 60 lines).
    partial: kind !== "command" && total > shown && shown > 0,
    sha: shortSha(block?.sha256),
    bytes: Number(block?.bytes) || 0,
    encoding: String(block?.encoding || ""),
    note: String(block?.note || ""),
    text: String(block?.text || ""),
    badge: "",
  };
  if (kind === "command") view.titleKey = "approval_command";
  else if (kind === "script") view.titleKey = "approval_script";
  else if (kind === "data") view.titleKey = "approval_stdin_data";
  else if (kind === "nested") {
    view.titleKey = "approval_nested";
    view.titleParams = { via: String(block?.via || "sh -c") };
  } else if (kind === "decoded") {
    const encoding = view.encoding || "base64";
    view.badge = encoding.toLowerCase() === "base64" ? "approval_decoded_base64" : "approval_decoded";
    view.titleKey = view.badge;
    view.titleParams = { encoding };
  } else if (kind === "binary") view.titleKey = "approval_binary";
  else if (kind === "warning") view.titleKey = "approval_warning";
  return view;
}

// The blocks of a card, or [] when it has none to show.
export function reviewBlocks(data) {
  const blocks = data?.review?.blocks;
  return Array.isArray(blocks) ? blocks.filter((item) => item && typeof item === "object").map(blockView) : [];
}

// Text for the line under a code block: line count, sha256 short.
export function blockMeta(view, t) {
  const parts = [];
  if (view.kind === "command" && view.lines <= 1) return "";
  if (view.lines) parts.push(t(view.lines === 1 ? "approval_line" : "approval_lines", { count: view.lines }));
  if (view.sha) parts.push(`sha256 ${view.sha}…`);
  return parts.join(" · ");
}

// --- why a call needs an approval (agent-worker 0.7.9+, readonly_reason) -------------------------
// e.g. "iptables -t nat -A … is not a listing option … [in: iptables -t nat -A PREROUTING -j DNAT]"
// or "… (inside pct exec 105 --)". Older workers send none: then the card shows nothing.

// Long reasons show this many characters first; a button opens the rest.
export const REASON_PREVIEW = 160;

// The reason split for the card: text, and the command it names ("[in: …]") for monospace.
export function reasonView(data, limit = REASON_PREVIEW) {
  const raw = data?.readonly_reason;
  if (typeof raw !== "string") return null;
  const full = raw.replace(/\s+/g, " ").trim();
  if (!full) return null;
  const found = /^(.*?)\s*\[in:\s*(.+?)\s*\]$/.exec(full);
  const text = found ? found[1] : full;
  const command = found ? found[2] : "";
  const cut = full.length > limit;
  return {
    full,
    text,
    command,
    cut,
    preview: cut ? `${full.slice(0, Math.max(1, limit - 1)).trimEnd()}…` : full,
  };
}
