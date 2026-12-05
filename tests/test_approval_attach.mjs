/**
 * Approval card blocks (approval_review.js) and the attach menu on touch screens (attach_menu.js).
 * Run: node tests/test_approval_attach.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { PREVIEW_LINES, blockMeta, blockView, previewOf, reviewBlocks, shortSha } from "../custom_components/ai_workspace/www/approval_review.js";
import { ATTACH_ITEMS, FILE_ACCEPT, IMAGE_ACCEPT, menuKey, wantsAttachMenu } from "../custom_components/ai_workspace/www/attach_menu.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const t = (key, vars = {}) => String(I18N.de[key] ?? key).replace(/\{(\w+)\}/g, (_m, name) => String(vars[name] ?? ""));

// --- approval blocks ---
const script = Array.from({ length: 40 }, (_v, i) => `echo ${i}`).join("\n");
assert.equal(PREVIEW_LINES, 15);
const preview = previewOf(script);
assert.equal(preview.cut, true);
assert.equal(preview.text.split("\n").length, 15);
assert.equal(preview.hidden, 25);
assert.equal(previewOf("a\nb").cut, false);
assert.equal(shortSha("AB".repeat(32)), "ab".repeat(6));
assert.equal(shortSha("not-a-sha"), "");

const card = {
  review: {
    blocks: [
      { kind: "command", code: "bash -s" },
      { kind: "script", code: script, lines: 80, sha256: "f".repeat(64), bytes: 400 },
      { kind: "decoded", code: "rm -rf /tmp/x", encoding: "base64", label: "Dekodiert aus base64 (nur zur Anzeige):" },
      { kind: "warning", text: "Encoded content (hex) could not be decoded" },
      { kind: "evil", code: "x" },
      null,
    ],
  },
};
const views = reviewBlocks(card);
assert.deepEqual(views.map((view) => view.kind), ["command", "script", "decoded", "warning", "code"]);
const [command, body, decoded] = views;
assert.equal(command.titleKey, "approval_command");
assert.equal(blockMeta(command, t), "");
assert.equal(body.titleKey, "approval_script");
assert.equal(body.preview.cut, true);
assert.equal(body.partial, true, "80 lines, 40 arrived");
assert.equal(blockMeta(body, t), "80 Zeilen · sha256 ffffffffffff…");
assert.equal(decoded.badge, "approval_decoded_base64");
assert.equal(t(decoded.badge), "Aus Base64 dekodiert");
assert.equal(blockView({ kind: "decoded", code: "x", encoding: "hex" }).badge, "approval_decoded");
assert.deepEqual(reviewBlocks({}), []);
assert.deepEqual(reviewBlocks({ review: { blocks: "x" } }), []);

// --- attach menu ---
const media = (matches) => (query) => ({ matches: Boolean(matches[query]) });
assert.equal(wantsAttachMenu(media({ "(pointer: coarse)": true })), true);
assert.equal(wantsAttachMenu(media({ "(hover: none)": true })), true);
assert.equal(wantsAttachMenu(media({})), false, "desktop: the file dialog opens directly");
assert.equal(wantsAttachMenu(undefined), false);
assert.equal(IMAGE_ACCEPT, "image/*");
assert.ok(FILE_ACCEPT.startsWith("image/*,") && FILE_ACCEPT.includes(".yaml"));
assert.deepEqual(ATTACH_ITEMS.map((item) => [item.label, item.input]), [
  ["attach_images", ".image-input"],
  ["attach_files", ".file-input"],
]);
assert.equal(menuKey("ArrowDown", 1, 2), 0);
assert.equal(menuKey("ArrowUp", 0, 2), 1);
assert.equal(menuKey("Home", 1, 2), 0);
assert.equal(menuKey("End", 0, 2), 1);
assert.equal(menuKey("Escape", 0, 2), "close");
assert.equal(menuKey("Tab", 0, 2), "close");
assert.equal(menuKey("a", 0, 2), null);
assert.equal(I18N.de.attach_images, "Bilder");
assert.equal(I18N.de.attach_files, "Dateien");

// chat.js: both composer variants carry both inputs, the paperclip asks the menu only on touch.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.match(chat, /class="image-input" type="file" accept="\$\{IMAGE_ACCEPT\}" multiple hidden/);
assert.match(chat, /class="file-input" type="file" accept="\$\{FILE_ACCEPT\}" multiple hidden/);
assert.match(chat, /querySelectorAll\("\.file-input, \.image-input"\)/);
assert.match(chat, /if \(wantsAttachMenu\(window\.matchMedia\?\.bind\(window\)\)\) toggleAttachMenu\(attach\);\s*else attach\.closest/);
assert.match(chat, /setAttribute\("role", "menu"\)/);
assert.match(chat, /setAttribute\("role", "menuitem"\)/);
assert.match(chat, /setAttribute\("aria-expanded", "true"\)/);
assert.match(chat, /listen\(window, "pointerdown"/);
// The approval card draws the blocks on every path (worker card and elicitation card).
assert.match(chat, /blocks\.forEach\(\(view\) => card\.append\(approvalBlock\(view, data\.id\)\)\);[\s\S]*blocks\.forEach\(\(view\) => card\.append\(approvalBlock\(view, data\.id\)\)\);/);
assert.match(chat, /setAttribute\("aria-expanded", "false"\)/);
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
assert.match(css, /\.attach-menu \{/);
assert.match(css, /\.approval-code\.expanded/);
console.log("approval + attach ok");
