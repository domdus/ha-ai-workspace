// Readable names for tool steps in the chat ("Zustand abfragen" instead of mcp__mcp__ha_get_state).
// Pure helpers (no DOM), tested in tests/test_tool_label.mjs; every language in tests/test_i18n_complete.mjs.

// Tool name (without the engine's mcp__server__ prefix) -> label key below.
const TOOL_KEYS = {
  ha_get_state: "get_state",
  getlivecontext: "get_state",
  ha_search_entities: "search",
  ha_deep_search: "search",
  ha_get_overview: "overview",
  ha_get_logs: "logs",
  ha_get_automation_traces: "traces",
  ha_config_get_automation: "get_automation",
  ha_config_set_automation: "set_automation",
  ha_bulk_control: "control",
  ha_call_service: "control",
  hassturnon: "control",
  hassturnoff: "control",
  ha_get_history: "history",
  ha_get_skill_guide: "skill_guide",
  ha_eval_template: "template",
  workspace_notes: "notes",
  list_chats: "list_chats",
  read_chat: "read_chat",
};

export const TOOL_I18N = {
  en: {
    get_state: "Get state",
    search: "Search entities",
    overview: "Home overview",
    logs: "Read logs",
    traces: "Automation traces",
    get_automation: "Read automation",
    set_automation: "Save automation",
    control: "Control devices",
    history: "State history",
    skill_guide: "Read guide",
    template: "Evaluate template",
    notes: "Update notes",
    list_chats: "List chats",
    read_chat: "Read chat",
    unknown: "Tool call",
  },
  de: {
    get_state: "Zustand abfragen",
    search: "Entitäten suchen",
    overview: "Übersicht abrufen",
    logs: "Logs lesen",
    traces: "Automations-Traces lesen",
    get_automation: "Automation lesen",
    set_automation: "Automation speichern",
    control: "Geräte steuern",
    history: "Verlauf abrufen",
    skill_guide: "Anleitung lesen",
    template: "Template auswerten",
    notes: "Notizen aktualisieren",
    list_chats: "Chats auflisten",
    read_chat: "Chat lesen",
    unknown: "Tool-Aufruf",
  },
  fr: {
    get_state: "Lire l'état",
    search: "Rechercher des entités",
    overview: "Vue d'ensemble",
    logs: "Lire les journaux",
    traces: "Traces d'automatisation",
    get_automation: "Lire l'automatisation",
    set_automation: "Enregistrer l'automatisation",
    control: "Piloter les appareils",
    history: "Historique d'état",
    skill_guide: "Lire le guide",
    template: "Évaluer le modèle",
    notes: "Mettre à jour les notes",
    list_chats: "Lister les discussions",
    read_chat: "Lire la discussion",
    unknown: "Appel d'outil",
  },
  es: {
    get_state: "Consultar estado",
    search: "Buscar entidades",
    overview: "Resumen de la casa",
    logs: "Leer registros",
    traces: "Trazas de automatización",
    get_automation: "Leer automatización",
    set_automation: "Guardar automatización",
    control: "Controlar dispositivos",
    history: "Historial de estado",
    skill_guide: "Leer guía",
    template: "Evaluar plantilla",
    notes: "Actualizar notas",
    list_chats: "Listar chats",
    read_chat: "Leer chat",
    unknown: "Llamada a herramienta",
  },
  it: {
    get_state: "Leggi stato",
    search: "Cerca entità",
    overview: "Panoramica casa",
    logs: "Leggi log",
    traces: "Tracce automazione",
    get_automation: "Leggi automazione",
    set_automation: "Salva automazione",
    control: "Controlla dispositivi",
    history: "Cronologia stato",
    skill_guide: "Leggi guida",
    template: "Valuta template",
    notes: "Aggiorna note",
    list_chats: "Elenca chat",
    read_chat: "Leggi chat",
    unknown: "Chiamata strumento",
  },
  nl: {
    get_state: "Status opvragen",
    search: "Entiteiten zoeken",
    overview: "Overzicht ophalen",
    logs: "Logs lezen",
    traces: "Automatiseringstraces",
    get_automation: "Automatisering lezen",
    set_automation: "Automatisering opslaan",
    control: "Apparaten bedienen",
    history: "Statusgeschiedenis",
    skill_guide: "Handleiding lezen",
    template: "Template evalueren",
    notes: "Notities bijwerken",
    list_chats: "Chats weergeven",
    read_chat: "Chat lezen",
    unknown: "Toolaanroep",
  },
  pl: {
    get_state: "Odczytaj stan",
    search: "Szukaj encji",
    overview: "Przegląd domu",
    logs: "Czytaj logi",
    traces: "Ślady automatyzacji",
    get_automation: "Odczytaj automatyzację",
    set_automation: "Zapisz automatyzację",
    control: "Steruj urządzeniami",
    history: "Historia stanów",
    skill_guide: "Czytaj przewodnik",
    template: "Oblicz szablon",
    notes: "Aktualizuj notatki",
    list_chats: "Lista czatów",
    read_chat: "Czytaj czat",
    unknown: "Wywołanie narzędzia",
  },
  cs: {
    get_state: "Zjistit stav",
    search: "Hledat entity",
    overview: "Přehled domova",
    logs: "Číst logy",
    traces: "Trasování automatizací",
    get_automation: "Číst automatizaci",
    set_automation: "Uložit automatizaci",
    control: "Ovládat zařízení",
    history: "Historie stavů",
    skill_guide: "Číst návod",
    template: "Vyhodnotit šablonu",
    notes: "Aktualizovat poznámky",
    list_chats: "Seznam chatů",
    read_chat: "Číst chat",
    unknown: "Volání nástroje",
  },
  sv: {
    get_state: "Hämta status",
    search: "Sök entiteter",
    overview: "Hemöversikt",
    logs: "Läs loggar",
    traces: "Automationsspår",
    get_automation: "Läs automation",
    set_automation: "Spara automation",
    control: "Styr enheter",
    history: "Statushistorik",
    skill_guide: "Läs guide",
    template: "Utvärdera mall",
    notes: "Uppdatera anteckningar",
    list_chats: "Lista chattar",
    read_chat: "Läs chatt",
    unknown: "Verktygsanrop",
  },
  ru: {
    get_state: "Получить состояние",
    search: "Поиск объектов",
    overview: "Обзор дома",
    logs: "Чтение журналов",
    traces: "Трассировки автоматизаций",
    get_automation: "Чтение автоматизации",
    set_automation: "Сохранение автоматизации",
    control: "Управление устройствами",
    history: "История состояний",
    skill_guide: "Чтение руководства",
    template: "Вычисление шаблона",
    notes: "Обновление заметок",
    list_chats: "Список чатов",
    read_chat: "Чтение чата",
    unknown: "Вызов инструмента",
  },
  ko: {
    get_state: "상태 조회",
    search: "엔터티 검색",
    overview: "집 개요",
    logs: "로그 읽기",
    traces: "자동화 추적",
    get_automation: "자동화 읽기",
    set_automation: "자동화 저장",
    control: "기기 제어",
    history: "상태 기록",
    skill_guide: "가이드 읽기",
    template: "템플릿 평가",
    notes: "메모 업데이트",
    list_chats: "채팅 목록",
    read_chat: "채팅 읽기",
    unknown: "도구 호출",
  },
  "zh-Hans": {
    get_state: "查询状态",
    search: "搜索实体",
    overview: "家庭概览",
    logs: "读取日志",
    traces: "自动化跟踪",
    get_automation: "读取自动化",
    set_automation: "保存自动化",
    control: "控制设备",
    history: "状态历史",
    skill_guide: "阅读指南",
    template: "计算模板",
    notes: "更新笔记",
    list_chats: "列出聊天",
    read_chat: "读取聊天",
    unknown: "工具调用",
  },
  "zh-Hant": {
    get_state: "查詢狀態",
    search: "搜尋實體",
    overview: "家庭概覽",
    logs: "讀取日誌",
    traces: "自動化追蹤",
    get_automation: "讀取自動化",
    set_automation: "儲存自動化",
    control: "控制裝置",
    history: "狀態歷史",
    skill_guide: "閱讀指南",
    template: "計算範本",
    notes: "更新筆記",
    list_chats: "列出聊天",
    read_chat: "讀取聊天",
    unknown: "工具呼叫",
  },
  az: {
    get_state: "Vəziyyəti yoxla",
    search: "Obyektləri axtar",
    overview: "Ev icmalı",
    logs: "Jurnalları oxu",
    traces: "Avtomatlaşdırma izləri",
    get_automation: "Avtomatlaşdırmanı oxu",
    set_automation: "Avtomatlaşdırmanı saxla",
    control: "Cihazları idarə et",
    history: "Vəziyyət tarixçəsi",
    skill_guide: "Bələdçini oxu",
    template: "Şablonu hesabla",
    notes: "Qeydləri yenilə",
    list_chats: "Söhbətləri sırala",
    read_chat: "Söhbəti oxu",
    unknown: "Alət çağırışı",
  },
  eo: {
    get_state: "Legi staton",
    search: "Serĉi entojn",
    overview: "Superrigardo de la hejmo",
    logs: "Legi protokolojn",
    traces: "Spuroj de aŭtomatigo",
    get_automation: "Legi aŭtomatigon",
    set_automation: "Konservi aŭtomatigon",
    control: "Regi aparatojn",
    history: "Historio de stato",
    skill_guide: "Legi gvidilon",
    template: "Taksi ŝablonon",
    notes: "Ĝisdatigi notojn",
    list_chats: "Listigi babilojn",
    read_chat: "Legi babilon",
    unknown: "Ilvoko",
  },
};

// Names that say nothing about the tool: an engine's result event without the call's name
// (Claude SDK tool_result: "tool"), or a wrapper.
const GENERIC = new Set(["", "tool", "tools", "mcp", "callmcptool", "call_mcp_tool", "call-mcp-tool"]);

export function isGenericToolName(name) {
  return GENERIC.has(String(name || "").trim().toLowerCase());
}

// The tool's own name without the engine's MCP prefix: mcp__mcp__ha_get_state -> ha_get_state.
export function bareToolName(name) {
  const raw = String(name || "").trim();
  const parts = raw.split("__");
  if (parts.length >= 3 && parts[0].toLowerCase() === "mcp" && parts.slice(2).join("__")) return parts.slice(2).join("__");
  return raw;
}

function stringsOf(lang) {
  const raw = String(lang || "en").replaceAll("_", "-");
  if (TOOL_I18N[raw]) return TOOL_I18N[raw];
  const lower = raw.toLowerCase();
  if (lower === "zh-tw" || lower === "zh-hk" || lower === "zh-mo") return TOOL_I18N["zh-Hant"];
  if (lower.startsWith("zh")) return TOOL_I18N["zh-Hans"];
  return TOOL_I18N[lower.split("-")[0]] || TOOL_I18N.en;
}

// The tool name from an event's text when the event has no usable name ("Calling X...", "Finished X").
export function toolNameFromText(text) {
  const raw = String(text || "").trim();
  const found = raw.match(/^(?:Calling|Finished)\s+(.+?)\s*(?:\.\.\.)?$/i) || raw.match(/^(.+?)\s+failed$/i);
  const name = found ? found[1].trim() : "";
  return isGenericToolName(name) ? "" : name;
}

// Readable label of a tool: a known one in the UI language, else its bare name, never just "tool".
export function toolLabel(name, lang) {
  const strings = stringsOf(lang);
  const bare = bareToolName(name);
  if (isGenericToolName(bare)) return strings.unknown || TOOL_I18N.en.unknown;
  const key = TOOL_KEYS[bare.toLowerCase()];
  if (key) return strings[key] || TOOL_I18N.en[key];
  return bare.toLowerCase() === "mcp" ? "MCP" : bare;
}

// The chip text: label plus a short target (an entity) when the event carries one.
export function chipLabel(name, target, lang) {
  const label = toolLabel(name, lang);
  const short = String(target || "").trim().slice(0, 60);
  return short ? `${label} · ${short}` : label;
}
