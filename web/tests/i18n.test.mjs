import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const DOMAINS = ["core", "chat", "work", "studio", "admin", "settings"];

// Encoded with Unicode escapes so release hygiene audits do not match this test file itself.
const OBSOLETE_JARGON = new RegExp(
  [
    "\u5408\u95f8",
    "\u91cd\u4eae",
    "\u8df3\u706f",
    "\u706f\u53f0",
    "\u8fde\u5e26\u7184\u706d",
    "\u4ea4\u4ed8\u706f",
    "\u5c01\u5370\u706f",
    "\u4f01\u4e1a\u5c01\u5370\u5de5\u5177\u5e93",
    "\u5ba1\u8ba1\u7248",
    "\u76cf\u706f",
    "\u706f\u76d2",
    "\u6b64\u706f",
    "\u524d\u5e8f\u706f",
    "\u5f85\u4eae\u706f",
    "\u4ea4\u4ed8\u4e8b\u5b9e",
    "\u5c01\u5370\u5904\u7406\u5668",
  ].join("|"),
);

async function loadTsModule(relPath) {
  const source = readFileSync(new URL(relPath, import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  }).outputText;
  return import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}#${Math.random()}`);
}

async function loadAllDictionaries() {
  const zh = {};
  const en = {};
  const duplicates = [];

  for (const domain of DOMAINS) {
    const zhMod = await loadTsModule(`../src/i18n/locales/${domain}.zh.ts`);
    const enMod = await loadTsModule(`../src/i18n/locales/${domain}.en.ts`);
    const zhDict = zhMod[`${domain}Zh`];
    const enDict = enMod[`${domain}En`];
    assert.ok(zhDict && typeof zhDict === "object", `missing export ${domain}Zh`);
    assert.ok(enDict && typeof enDict === "object", `missing export ${domain}En`);

    for (const [k, v] of Object.entries(zhDict)) {
      if (k in zh) duplicates.push(`${domain}.zh: ${k}`);
      zh[k] = v;
    }
    for (const [k, v] of Object.entries(enDict)) {
      if (k in en) duplicates.push(`${domain}.en: ${k}`);
      en[k] = v;
    }
  }
  return { zh, en, duplicates };
}

function extractPlaceholders(text) {
  const set = new Set();
  for (const match of String(text).matchAll(/\{(\w+)\}/g)) {
    set.add(match[1]);
  }
  return [...set].sort();
}

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => map.get(k) ?? null,
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
  };
}

async function loadRuntime(zh, en) {
  const vueUrl = import.meta.resolve("vue");
  const zhUrl = `data:text/javascript;base64,${Buffer.from(`export const zh = ${JSON.stringify(zh)};`).toString("base64")}`;
  const enUrl = `data:text/javascript;base64,${Buffer.from(`export const en = ${JSON.stringify(en)};`).toString("base64")}`;
  const source = readFileSync(new URL("../src/i18n/index.ts", import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  }).outputText
    .replace(/from ["']vue["']/g, `from "${vueUrl}"`)
    .replace(/from ["']\.\/zh["']/g, `from "${zhUrl}"`)
    .replace(/from ["']\.\/en["']/g, `from "${enUrl}"`);
  return import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}#${Math.random()}`);
}

test("zh and en locale dictionaries have 100% key parity, no duplicates, and no empty values", async () => {
  const { zh, en, duplicates } = await loadAllDictionaries();
  assert.deepEqual(duplicates, [], `Duplicate keys across domains: ${duplicates.join(", ")}`);

  const zhKeys = Object.keys(zh).sort();
  const enKeys = Object.keys(en).sort();
  const missingInEn = zhKeys.filter((k) => !(k in en));
  const extraInEn = enKeys.filter((k) => !(k in zh));
  assert.deepEqual(missingInEn, [], `Keys missing in en: ${missingInEn.join(", ")}`);
  assert.deepEqual(extraInEn, [], `Extra keys in en: ${extraInEn.join(", ")}`);

  const emptyZh = zhKeys.filter((k) => typeof zh[k] !== "string" || zh[k].trim() === "");
  const emptyEn = enKeys.filter((k) => typeof en[k] !== "string" || en[k].trim() === "");
  assert.deepEqual(emptyZh, [], `Empty zh values: ${emptyZh.join(", ")}`);
  assert.deepEqual(emptyEn, [], `Empty en values: ${emptyEn.join(", ")}`);
});

test("zh and en locale dictionaries preserve identical {placeholder} variables", async () => {
  const { zh, en } = await loadAllDictionaries();
  const mismatches = [];
  for (const key of Object.keys(zh)) {
    const a = extractPlaceholders(zh[key]);
    const b = extractPlaceholders(en[key]);
    if (a.join(",") !== b.join(",")) {
      mismatches.push(`${key}: zh={${a.join(",")}} vs en={${b.join(",")}}`);
    }
  }
  assert.deepEqual(mismatches, [], `Placeholder mismatches:\n${mismatches.join("\n")}`);
});

test("locale dictionaries contain zero obsolete product jargon", async () => {
  const { zh, en } = await loadAllDictionaries();
  const hits = [];
  for (const [k, v] of Object.entries(zh)) {
    if (OBSOLETE_JARGON.test(v)) hits.push(`zh[${k}]`);
  }
  for (const [k, v] of Object.entries(en)) {
    if (OBSOLETE_JARGON.test(v)) hits.push(`en[${k}]`);
  }
  assert.deepEqual(hits, [], `Obsolete jargon found in: ${hits.join(", ")}`);
});

test("locale dictionaries use unified Resultflow terminology", async () => {
  const { zh, en } = await loadAllDictionaries();
  const zhHits = Object.entries(zh)
    .filter(([, v]) => /工单/.test(v))
    .map(([k]) => `zh[${k}]`);
  const enHits = Object.entries(en)
    .filter(([, v]) => /\bwork[- ]orders?\b/i.test(v))
    .map(([k]) => `en[${k}]`);
  assert.deepEqual(zhHits, [], `Unmigrated ZH term found in: ${zhHits.join(", ")}`);
  assert.deepEqual(enHits, [], `Unmigrated EN term found in: ${enHits.join(", ")}`);
});

test("i18n runtime switches reactively, interpolates params, and persists to localStorage", async (t) => {
  const prev = {
    localStorage: globalThis.localStorage,
    window: globalThis.window,
    document: globalThis.document,
  };
  t.after(() => {
    Object.assign(globalThis, prev);
  });

  const store = makeStorage();
  store.setItem("pulla_locale", "zh");
  globalThis.localStorage = store;
  globalThis.window = new EventTarget();
  globalThis.document = {
    documentElement: { lang: "zh-CN" },
    title: "",
    createElement: () => ({}),
  };

  const { zh, en } = await loadAllDictionaries();
  const i18n = await loadRuntime(zh, en);

  assert.equal(i18n.locale.value, "zh");
  assert.equal(i18n.isEn.value, false);
  assert.equal(i18n.t("nav.workOrders"), "成果流");
  assert.equal(i18n.t("notice.unread", { count: 3 }), "3 条未读");

  i18n.setLocale("en");
  assert.equal(i18n.locale.value, "en");
  assert.equal(i18n.isEn.value, true);
  assert.equal(store.getItem("pulla_locale"), "en");
  assert.equal(globalThis.document.documentElement.lang, "en");
  assert.equal(i18n.t("nav.workOrders"), "Resultflows");
  assert.equal(i18n.t("notice.unread", { count: 3 }), "3 unread");

  i18n.toggleLocale();
  assert.equal(i18n.locale.value, "zh");
  assert.equal(store.getItem("pulla_locale"), "zh");
  assert.equal(globalThis.document.documentElement.lang, "zh-CN");
});
