/** Render Markdown with marked (GFM: headings, tables, lists, code) and sanitize with DOMPurify. */
import DOMPurify from "dompurify";
import { Renderer, marked } from "marked";
import { t } from "./i18n";

const LANG_LABELS: Record<string, string> = {
  sh: "Shell",
  bash: "Shell",
  zsh: "Shell",
  shell: "Shell",
  py: "Python",
  python: "Python",
  js: "JavaScript",
  javascript: "JavaScript",
  ts: "TypeScript",
  typescript: "TypeScript",
  json: "JSON",
  yaml: "YAML",
  yml: "YAML",
  sql: "SQL",
  html: "HTML",
  css: "CSS",
  md: "Markdown",
  markdown: "Markdown",
  vue: "Vue",
  go: "Go",
  java: "Java",
  rust: "Rust",
};

function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

const renderer = new Renderer();
renderer.code = function ({ text, lang }: { text: string; lang?: string }) {
  const key = (lang || "").trim().split(/\s+/)[0].toLowerCase();
  const label = key ? LANG_LABELS[key] || key : t("chat.codeLabel");
  const safeLang = escapeHtml(key);
  return (
    `<div class="code-block"><div class="code-head"><span class="code-lang">${escapeHtml(label)}</span>` +
    `<span class="code-copy" role="button" tabindex="0" data-copy="1">${escapeHtml(t("chat.copy"))}</span></div>` +
    `<pre><code${safeLang ? ` class="language-${safeLang}"` : ""}>${escapeHtml(text)}</code></pre></div>`
  );
};
renderer.table = function (token) {
  // Wrap tables so wide ones scroll instead of squeezing columns.
  const html = Renderer.prototype.table.call(this, token);
  return `<div class="table-scroll">${html}</div>`;
};

marked.setOptions({ gfm: true, breaks: true, renderer });

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

export function renderMarkdown(source: string): string {
  const html = marked.parse(source ?? "", { async: false }) as string;
  return DOMPurify.sanitize(html, {
    USE_PROFILES: { html: true },
    ADD_ATTR: ["data-copy", "role", "tabindex"],
    FORBID_TAGS: ["style", "script", "iframe", "form", "input", "button", "img"],
    FORBID_ATTR: ["style", "onerror", "onclick"],
  });
}

/** Wrap matches of `needle` in text nodes with <mark>, leaving tags intact. */
export function highlightHtml(html: string, needle: string): string {
  const q = (needle || "").trim();
  if (!q) return html;
  const pattern = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  return html
    .split(/(<[^>]+>)/g)
    .map((part) => (part.startsWith("<") ? part : part.replace(pattern, (hit) => `<mark class="hit">${hit}</mark>`)))
    .join("");
}
