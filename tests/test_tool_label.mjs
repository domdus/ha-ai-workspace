/**
 * Tool steps in the chat show the tool's readable name, never the generic "tool".
 * Run: node tests/test_tool_label.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  TOOL_I18N,
  bareToolName,
  chipLabel,
  isGenericToolName,
  toolLabel,
  toolNameFromText,
} from "../custom_components/ai_workspace/www/tool_i18n.js";

// The engine's MCP prefix goes: mcp__server__tool -> tool.
assert.equal(bareToolName("mcp__mcp__ha_get_state"), "ha_get_state");
assert.equal(bareToolName("mcp__notes__workspace_notes"), "workspace_notes");
assert.equal(bareToolName("mcp__chats__read_chat"), "read_chat");
assert.equal(bareToolName("mcp__agent-worker__agent_run"), "agent_run");
assert.equal(bareToolName("ha_get_state"), "ha_get_state");
assert.equal(bareToolName("Bash"), "Bash");

// Generic names (Claude SDK result events, wrappers) say nothing.
for (const name of ["tool", "Tool", "", "mcp", "CallMcpTool"]) assert.ok(isGenericToolName(name), name);
assert.ok(!isGenericToolName("ha_get_state"));

// Known tools read in the UI language.
assert.equal(toolLabel("mcp__mcp__ha_get_state", "de"), "Zustand abfragen");
assert.equal(toolLabel("mcp__mcp__ha_get_state", "en"), "Get state");
assert.equal(toolLabel("mcp__notes__workspace_notes", "de"), "Notizen aktualisieren");
assert.equal(toolLabel("mcp__chats__list_chats", "fr"), "Lister les discussions");
assert.equal(toolLabel("mcp__mcp__ha_config_set_automation", "de-DE"), "Automation speichern");
assert.equal(toolLabel("mcp__mcp__ha_get_logs", "zh-TW"), "讀取日誌");
assert.equal(toolLabel("mcp__mcp__ha_get_logs", "zh"), "读取日志");
assert.equal(toolLabel("mcp__mcp__ha_get_logs", "xx"), "Read logs");
// Unknown tools: the bare name, not the prefix.
assert.equal(toolLabel("mcp__mcp__ha_some_new_tool", "de"), "ha_some_new_tool");
assert.equal(toolLabel("Bash", "de"), "Bash");
// Nothing known at all: a readable word, never "tool".
assert.equal(toolLabel("tool", "de"), "Tool-Aufruf");
assert.equal(toolLabel("", "en"), "Tool call");
for (const lang of Object.keys(TOOL_I18N)) {
  assert.notEqual(toolLabel("tool", lang).toLowerCase(), "tool", lang);
  assert.notEqual(toolLabel("mcp__mcp__ha_get_state", lang), "ha_get_state", lang);
}

// The target entity follows the label.
assert.equal(chipLabel("mcp__mcp__ha_get_state", "light.kueche", "de"), "Zustand abfragen · light.kueche");
assert.equal(chipLabel("mcp__mcp__ha_get_state", "", "de"), "Zustand abfragen");

// Name from an event's text when the name field is generic.
assert.equal(toolNameFromText("Calling mcp__mcp__ha_get_state..."), "mcp__mcp__ha_get_state");
assert.equal(toolNameFromText("Finished mcp__mcp__ha_get_state"), "mcp__mcp__ha_get_state");
assert.equal(toolNameFromText("ha_get_state failed"), "ha_get_state");
assert.equal(toolNameFromText("Finished"), "");
assert.equal(toolNameFromText("Tool failed"), "");
assert.equal(toolNameFromText("Calling tool..."), "");

// The chat: an end event's generic name never replaces the start chip's name or text.
const chatSrc = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const addChip = chatSrc.slice(chatSrc.indexOf("  function addChip("), chatSrc.indexOf("  // A tool step that ended with an error"));
assert.match(addChip, /const name = chipToolId\(event\);/);
assert.match(addChip, /if \(name && \(!pending\.dataset\.tool \|\| isGenericToolName\(pending\.dataset\.tool\)\)\)/);
assert.doesNotMatch(addChip, /if \(label\) pending\.textContent = label;/);
assert.doesNotMatch(addChip, /if \(name\) pending\.dataset\.tool = name;/);
assert.match(chatSrc, /function chipToolId\(event\) \{\n\s+const name = String\(event\?\.name \|\| ""\)\.trim\(\);\n\s+if \(!isGenericToolName\(name\)\) return name;/);

console.log("tool labels ok");
