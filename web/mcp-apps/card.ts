import { CardHost, cardMsg as L, isCardEn, type Data, type Result } from "./host";
import { buildActionPreviewRows } from "../src/utils/actionPreview";
import {
  DEFAULT_PAGE_SIZE,
  extractPreparedPayload,
  formatRawExcerpt,
  formatSingleRowJson,
  inspectStructuredValue,
  sliceList,
  sliceObject,
  sliceRecords,
} from "../src/utils/structuredPreview";
import { describeFiles } from "../src/utils/fileContract";
import { hasProtocolError, outcomeNotes } from "../src/utils/orderOutcome";
import { keepStepOpen } from "../src/utils/workStatus";
import type { OrderOutcome, OutcomeFlag } from "../src/types/work";
import "./card.css";

document.documentElement.lang = isCardEn() ? "en" : "zh-CN";

const host = new CardHost();
const main = document.querySelector("main")!,
  status = document.querySelector<HTMLElement>('[role="status"]')!;
let data: Data = {},
  busy = false;
// Strict-mode deployments bind Web approval to this card instance.
function randomId() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}
const cardKey = randomId();
function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  parent: Element,
  text?: string,
) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}
function button(
  parent: Element,
  text: string,
  fn: () => void,
  primary = false,
) {
  const b = el("button", parent, text);
  b.type = "button";
  if (primary) b.className = "primary";
  b.onclick = () => {
    if (!busy) fn();
  };
  return b;
}
function link(parent: Element, url: string, title: string) {
  let target: URL;
  try {
    target = new URL(url);
  } catch {
    return;
  }
  if (!["https:", "http:"].includes(target.protocol)) return;
  const a = el("a", parent, title);
  a.href = target.href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  if (host.getHostCapabilities().openLinks)
    a.onclick = (e) => {
      e.preventDefault();
      void host.openLink(a.href).catch(showError);
    };
}
function showError(e: unknown) {
  status.textContent = e instanceof Error ? e.message : String(e);
}
function view(value: unknown) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}
function details(parent: Element, title: string, content: unknown) {
  const d = el("details", parent);
  el("summary", d, title);
  el("pre", d, view(content));
  return d;
}
function lazyRawDetails(parent: Element, title: string, raw: unknown) {
  const d = el("details", parent);
  d.className = "sp-raw";
  el("summary", d, title);
  let loaded = false;
  d.ontoggle = () => {
    if (!d.open || loaded) return;
    loaded = true;
    const excerpt = formatRawExcerpt(raw);
    if (excerpt.truncated) {
      const note = el(
        "p",
        d,
        L(
          `原始内容较长，已截断展示前 ${excerpt.shownChars} 字符；完整原件可在成果流原件区查看或下载。`,
          `Content truncated to the first ${excerpt.shownChars} characters; inspect or download the full original in the resultflow.`,
        ),
      );
      note.className = "sp-meta";
    }
    el("pre", d, excerpt.text);
  };
  return d;
}
function renderStructuredValue(parent: Element, value: unknown, nested = false, submitScope = false): boolean {
  const info = inspectStructuredValue(value);
  if (info.kind === "scalar") return false;
  const box = el("div", parent);
  box.className = "sp-box";
  const showScope = (bar: Element, shown: number, total: number) => {
    bar.querySelector(".sp-filter-scope")?.remove();
    if (!submitScope || shown >= total) return;
    el("span", bar, L(
      `筛选仅用于预览查看（当前显示 ${shown} / ${total} 项），不影响实际提交内容`,
      `Filter is for preview only (showing ${shown} / ${total} items) and does not change what will be submitted.`,
    )).className = "sp-filter-scope";
  };
  if (info.kind === "records") {
    let query = "";
    let page = 0;
    const expandedRows = new Set<number>();
    const bar = el("div", box);
    bar.className = "sp-bar";
    const badge = el("span", bar, L(`共 ${info.total} 条`, `${info.total} rows`));
    badge.className = "sp-badge";
    if (info.totalColumns > info.columns.length) {
      const colNote = el(
        "span",
        bar,
        L(`展示前 ${info.columns.length}/${info.totalColumns} 列`, `Showing ${info.columns.length}/${info.totalColumns} columns`),
      );
      colNote.className = "sp-meta";
    }
    if (info.total > 5) {
      const filter = el("input", bar);
      filter.type = "search";
      filter.className = "sp-filter";
      filter.placeholder = L("按关键字筛选…", "Filter by text…");
      filter.setAttribute("aria-label", filter.placeholder);
      filter.oninput = () => {
        query = filter.value;
        page = 0;
        draw();
      };
    }
    const body = el("div", box);
    const pager = el("div", box);
    pager.className = "sp-pager";
    const draw = () => {
      body.textContent = "";
      pager.textContent = "";
      const slice = sliceRecords(info, { query, page, pageSize: DEFAULT_PAGE_SIZE });
      showScope(bar, slice.filteredTotal, info.total);
      page = slice.page;
      if (!slice.items.length) {
        const empty = el("p", body, L("没有匹配的记录。", "No matching rows."));
        empty.className = "sp-meta";
      } else {
        const wrap = el("div", body);
        wrap.className = "sp-table-wrap";
        const table = el("table", wrap);
        table.className = "sp-table";
        const headRow = el("tr", el("thead", table));
        el("th", headRow, "#").className = "sp-idx";
        for (const col of info.columns) el("th", headRow, col);
        const tbody = el("tbody", table);
        for (const item of slice.items) {
          const isOpen = expandedRows.has(item.index);
          const tr = el("tr", tbody);
          tr.className = isOpen ? "sp-row-click is-expanded" : "sp-row-click";
          tr.title = L("点击展开或收起该行完整原始 JSON", "Click to expand/collapse full row JSON");
          tr.onclick = () => {
            if (expandedRows.has(item.index)) expandedRows.delete(item.index);
            else expandedRows.add(item.index);
            draw();
          };
          const idxTd = el("td", tr);
          idxTd.className = "sp-idx";
          el("span", idxTd, isOpen ? "▾ " : "▸ ").className = "sp-caret";
          el("span", idxTd, String(item.index));
          if (item.extraFieldCount > 0) {
            const extra = el("span", idxTd, `+${item.extraFieldCount}`);
            extra.className = "sp-extra-badge";
            extra.title = L(
              `另有 ${item.extraFieldCount} 个未在表格列出的字段，点击查看该行完整 JSON`,
              `${item.extraFieldCount} additional fields not shown in table columns; click to view full row JSON`,
            );
          }
          for (const cell of item.cells) {
            const td = el("td", tr, cell);
            td.title = cell;
          }
          if (isOpen) {
            const detailTr = el("tr", tbody);
            detailTr.className = "sp-row-detail";
            const detailTd = el("td", detailTr);
            detailTd.colSpan = info.columns.length + 1;
            const pre = el("pre", detailTd, formatSingleRowJson(item.raw));
            pre.className = "sp-row-json";
          }
        }
      }
      if (slice.totalPages > 1 || query.trim()) {
        const range = el(
          "span",
          pager,
          L(
            `第 ${slice.start}–${slice.end} / 共 ${slice.filteredTotal} 条`,
            `${slice.start}–${slice.end} of ${slice.filteredTotal}`,
          ),
        );
        range.className = "sp-meta";
        if (slice.totalPages > 1) {
          const btns = el("div", pager);
          btns.className = "sp-pager-btns";
          const prev = el("button", btns, L("上一页", "Prev"));
          prev.type = "button";
          prev.disabled = slice.page <= 0;
          prev.onclick = () => { page = slice.page - 1; draw(); };
          el("span", btns, `${slice.page + 1} / ${slice.totalPages}`).className = "sp-meta";
          const next = el("button", btns, L("下一页", "Next"));
          next.type = "button";
          next.disabled = slice.page >= slice.totalPages - 1;
          next.onclick = () => { page = slice.page + 1; draw(); };
        }
      }
    };
    draw();
    lazyRawDetails(box, L("查看原始 JSON", "View raw JSON"), info.raw);
    return true;
  }
  if (info.kind === "list") {
    let query = "";
    let page = 0;
    const bar = el("div", box);
    bar.className = "sp-bar";
    el("span", bar, L(`共 ${info.total} 项`, `${info.total} items`)).className = "sp-badge";
    if (info.total > 10) {
      const filter = el("input", bar);
      filter.type = "search";
      filter.className = "sp-filter";
      filter.placeholder = L("按关键字筛选…", "Filter by text…");
      filter.oninput = () => { query = filter.value; page = 0; draw(); };
    }
    const body = el("div", box);
    const pager = el("div", box);
    pager.className = "sp-pager";
    const draw = () => {
      body.textContent = "";
      pager.textContent = "";
      const slice = sliceList(info, { query, page, pageSize: DEFAULT_PAGE_SIZE });
      showScope(bar, slice.filteredTotal, info.total);
      page = slice.page;
      if (!slice.items.length) {
        el("p", body, L("没有匹配的记录。", "No matching items.")).className = "sp-meta";
      } else {
        const list = el("ol", body);
        list.className = "sp-list";
        for (const item of slice.items) {
          const li = el("li", list);
          el("span", li, `${item.index}. `).className = "sp-idx";
          el("span", li, item.text);
        }
      }
      if (slice.totalPages > 1 || query.trim()) {
        el("span", pager, L(`第 ${slice.start}–${slice.end} / 共 ${slice.filteredTotal} 条`, `${slice.start}–${slice.end} of ${slice.filteredTotal}`)).className = "sp-meta";
        if (slice.totalPages > 1) {
          const btns = el("div", pager);
          btns.className = "sp-pager-btns";
          const prev = el("button", btns, L("上一页", "Prev"));
          prev.type = "button";
          prev.disabled = slice.page <= 0;
          prev.onclick = () => { page = slice.page - 1; draw(); };
          el("span", btns, `${slice.page + 1} / ${slice.totalPages}`).className = "sp-meta";
          const next = el("button", btns, L("下一页", "Next"));
          next.type = "button";
          next.disabled = slice.page >= slice.totalPages - 1;
          next.onclick = () => { page = slice.page + 1; draw(); };
        }
      }
    };
    draw();
    lazyRawDetails(box, L("查看原始 JSON", "View raw JSON"), info.raw);
    return true;
  }
  if (info.kind === "object") {
    let query = "";
    let page = 0;
    const bar = el("div", box);
    bar.className = "sp-bar";
    el("span", bar, L(`共 ${info.totalKeys} 个字段`, `${info.totalKeys} fields`)).className = "sp-badge";
    if (info.totalKeys > 10) {
      const filter = el("input", bar);
      filter.type = "search";
      filter.className = "sp-filter";
      filter.placeholder = L("按关键字筛选…", "Filter by text…");
      filter.oninput = () => { query = filter.value; page = 0; draw(); };
    }
    const body = el("div", box);
    const pager = el("div", box);
    pager.className = "sp-pager";
    const draw = () => {
      body.textContent = "";
      pager.textContent = "";
      const slice = sliceObject(info, { query, page, pageSize: DEFAULT_PAGE_SIZE });
      showScope(bar, slice.filteredTotal, info.totalKeys);
      page = slice.page;
      if (!slice.items.length) {
        el("p", body, L("没有匹配的字段。", "No matching fields.")).className = "sp-meta";
      } else {
        const dl = el("dl", body);
        dl.className = "sp-kv";
        for (const entry of slice.items) {
          el("dt", dl, entry.key);
          const dd = el("dd", dl);
          if (entry.isNestedCollection && !nested) {
            renderStructuredValue(dd, entry.raw, true, submitScope);
          } else {
            dd.textContent = entry.summary;
          }
        }
      }
      if (slice.totalPages > 1 || query.trim()) {
        el("span", pager, L(`第 ${slice.start}–${slice.end} / 共 ${slice.filteredTotal} 条`, `${slice.start}–${slice.end} of ${slice.filteredTotal}`)).className = "sp-meta";
        if (slice.totalPages > 1) {
          const btns = el("div", pager);
          btns.className = "sp-pager-btns";
          const prev = el("button", btns, L("上一页", "Prev"));
          prev.type = "button";
          prev.disabled = slice.page <= 0;
          prev.onclick = () => { page = slice.page - 1; draw(); };
          el("span", btns, `${slice.page + 1} / ${slice.totalPages}`).className = "sp-meta";
          const next = el("button", btns, L("下一页", "Next"));
          next.type = "button";
          next.disabled = slice.page >= slice.totalPages - 1;
          next.onclick = () => { page = slice.page + 1; draw(); };
        }
      }
    };
    draw();
    lazyRawDetails(box, L("查看原始 JSON", "View raw JSON"), info.raw);
    return true;
  }
  const bar = el("div", box);
  bar.className = "sp-bar";
  el("span", bar, L(`共 ${info.length} 字符`, `${info.length} chars`)).className = "sp-badge";
  const excerpt = el("div", box, info.excerpt);
  excerpt.className = "sp-excerpt";
  lazyRawDetails(box, L("查看原始文本", "View raw text"), info.raw);
  return true;
}
function field(parent: Element, title: string, initial = "", multi = false) {
  const l = el("label", parent, title),
    input = multi ? el("textarea", l) : el("input", l);
  input.value = initial;
  return input;
}
function jsonInput(input: HTMLInputElement | HTMLTextAreaElement) {
  try {
    const v = JSON.parse(input.value || "{}");
    if (v && typeof v === "object" && !Array.isArray(v)) return v;
  } catch {}
  throw new Error(L("请输入有效的参数对象", "Please enter a valid JSON parameter object"));
}
function result(r: Result) {
  if (r.isError)
    throw new Error(r.content?.map((c) => c.text).join("\n") || L("操作未完成", "Operation did not complete"));
  return r.structuredContent ?? {};
}
let refreshing: Promise<void> | undefined;
// Re-read only the live order. A failed or out-of-date confirmation is never replayed.
async function refreshOrder() {
  const current = data;
  if (busy || document.hidden || !current.order_id || !current.steps || current.view === "process"
    || current.snapshot_revision != null || current.historical || current.file || current.goal_met) return;
  try {
    const fresh = result(await host.callServerTool("get_order", orderRef()));
    if (data !== current || fresh.order_id !== current.order_id) return;
    if (fresh.revision === current.revision && fresh.preview?.preview_digest === current.preview?.preview_digest) return;
    data = fresh;
    render();
    status.textContent = L("已同步最新进度", "Progress updated");
  } catch (e) { if (data === current) showError(e); }
}
// Focusing a button must not consume the host's single tool-call slot.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !busy && !refreshing)
    refreshing = refreshOrder().finally(() => { refreshing = undefined; });
});

async function call(name: string, args: Data, label: string, mutating = false, trigger?: HTMLButtonElement) {
  if (busy) return;
  busy = true;
  const current = data;
  const buttons = main.querySelectorAll<HTMLButtonElement>("button:enabled");
  buttons.forEach(b => { b.disabled = true; });
  if (trigger) trigger.textContent = mutating ? L("正在提交…", "Submitting…") : L("正在读取…", "Loading…");
  main.before(status);
  status.textContent = L("正在办理…", "Working…");
  main.setAttribute("aria-busy", "true");
  try {
    if (refreshing) await refreshing;
    if (data !== current) {
      status.textContent = L("进度已变，请核对最新内容。", "Progress changed. Review the latest details.");
      return;
    }
    const next = result(
      await host.callServerTool(
        name,
        args,
        name.startsWith("app_") ? { "io.pulla/card-key": cardKey } : undefined,
      ),
    );
    if (next.needs_pairing) {
      status.textContent = next.message + " ";
      link(status, next.web_url, L("前往 Pulla 授权这张卡", "Authorize this card in Pulla"));
      return;
    }
    data = next;
    render();
    status.textContent = "";
    if (mutating) {
      const receipt = next.receipt;
      const doneText = next.frozen ? L("等待核对，请勿重发", "Awaiting reconciliation. Do not resend.")
        : receipt ? receiptLabel(receipt)
        : next.goal_met ? L("已归档", "Archived")
        : next.preview ? L("预览待确认", "Preview awaiting confirmation")
        : label + L(" · 已更新", " · Updated");
      status.textContent = doneText;
      const revText = next.order_id
        ? " · " + next.order_id + (isCardEn() ? " · Rev " : " · 修订 ") + next.revision
        : "";
      const text = [next.result_conclusion, doneText + revText, ...outcomeLabels(next.outcome)].filter(Boolean).join(" · ") + (receipt && !receipt.adopted && !next.frozen
        ? L("。请用 pulla_get_order 查阅回执原文，决定是否用 pulla_submit_step 的 receipt_ids 采纳。",
            ". Inspect the original with pulla_get_order before deciding whether to adopt via pulla_submit_step receipt_ids.")
        : "");
      const caps = host.getHostCapabilities();
      if (caps.updateModelContext?.text)
        await host.updateModelContext(text).catch(() => {});
      else if (caps.message?.text) await host.sendMessage(text).catch(() => {});
    }
  } catch (e) {
    showError(e);
    if (mutating && current.order_id && current.steps && data === current) {
      const error = status.textContent;
      status.textContent = L("正在核对最新进度…", "Checking current progress…");
      try {
        const fresh = result(await host.callServerTool("get_order", orderRef()));
        if (fresh.order_id !== current.order_id || !fresh.steps) throw new Error();
        data = fresh;
        render();
        status.textContent = [error, L("已重新查单，请核对下方进度。", "Order reloaded. Check the latest progress below.")].join(" ");
      } catch {
        main.replaceChildren();
        status.textContent = [error, L("暂时无法核对结果，请勿重发。", "Could not verify the result. Do not resend.")].join(" ");
        action(main, L("重新查单", "Reload order"), "get_order", orderRef, false, false);
      }
    }
  } finally {
    if (trigger) trigger.textContent = label;
    buttons.forEach(b => { b.disabled = false; });
    busy = false;
    main.removeAttribute("aria-busy");
  }
}
function action(
  parent: Element,
  label: string,
  name: string,
  args: () => Data,
  primary = false,
  mutation = true,
) {
  const trigger = button(
    parent,
    label,
    () => {
      try {
        void call(name, args(), label, mutation, trigger);
      } catch (e) {
        showError(e);
      }
    },
    primary,
  );
}
function section(title: string) {
  const sec = el("section", main);
  el("h2", sec, title);
  return sec;
}
function orderRef() {
  return { kind: data.kind, order_id: data.order_id };
}
function orderControl(
  parent: Element,
  label: string,
  op: string,
  step?: string,
  extra: () => Data = () => ({}),
) {
  action(
    parent,
    label,
    "app_order_control",
    () => ({
      ...orderRef(),
      op,
      revision: data.revision,
      ...(step ? { step } : {}),
      ...extra(),
    }),
    op === "confirm",
  );
}
// Bound values are displayed separately. Only the advertised editable keys go back.
function parameterEditor(parent: Element, prepared: Data, proposal: Data): () => Data {
  if (!prepared.parameters?.length) {
    const input = field(parent, L("业务参数", "Parameters"), view(proposal), true);
    return () => jsonInput(input);
  }
  const controls: [string, () => unknown][] = [];
  for (const f of prepared.parameters as Data[]) {
    if (prepared.editable && !prepared.editable.includes(f.name)) continue;
    const original = proposal[f.name];
    const title = [f.label || f.name, f.unit].filter(Boolean).join(" · ");
    if (f.type === "file") {
      if (original) {
        el("p", parent, title + " · " + original.filename);
        controls.push([f.name, () => original]);
      }
      continue;
    }
    if (f.type === "boolean" || f.options?.length) {
      const select = el("select", el("label", parent, title));
      el("option", select, "—").value = "";
      const choices = f.type === "boolean" ? ["true", "false"] : f.options;
      for (const value of choices) {
        const label = f.type === "boolean" ? (value === "true" ? L("是", "Yes") : L("否", "No")) : value;
        el("option", select, label).value = value;
      }
      select.value = String(original ?? "");
      controls.push([f.name, () => select.value === "" ? undefined : f.type === "boolean" ? select.value === "true" : select.value]);
    } else {
      const input = field(parent, title, original == null ? "" : view(original), f.type === "json");
      if (input instanceof HTMLInputElement && ["number", "integer"].includes(f.type)) {
        input.type = "number";
        input.step = f.type === "integer" ? "1" : "any";
      }
      controls.push([f.name, () => input.value.trim() === "" ? undefined : input.value]);
    }
    if (f.description) el("small", parent, f.description);
  }
  return () => Object.fromEntries(controls.map(([name, read]) => [name, read()]).filter(([, value]) => value !== undefined));
}
function confirmCard() {
  const preview = data.preview,
    frozen = data.frozen;
  if (preview) {
    const sec = section(L("外部写入预览", "External Write Preview"));
    const step = (data.steps ?? []).find((s: Data) => s.id === preview.step);
    const prepared = preview.prepared ?? {};
    el("p", sec, [step?.label || preview.step, preview.capability_title].filter(Boolean).join(" · "));
    const target = [preview.target?.system, preview.target?.identifier].filter(Boolean).join(" · ");
    const targetHead = el("p", sec);
    targetHead.className = "preview-target";
    if (target) el("strong", targetHead, target);
    if (preview.order_revision != null) {
      const rev = el("span", targetHead, "r" + preview.order_revision);
      rev.className = "rev-badge";
    }
    if (!targetHead.childNodes.length) targetHead.remove();
    if (preview.current_snapshot != null) {
      el("h3", sec, L("模板指定的对照快照", "Comparison snapshot"));
      if (!renderStructuredValue(sec, preview.current_snapshot, false, false)) {
        el("pre", sec, view(preview.current_snapshot));
      }
    } else {
      el("p", sec, L("暂无指定的对照快照", "No comparison snapshot"));
    }
    el("h3", sec, L("拟提交参数", "Proposed parameters"));
    const rows = buildActionPreviewRows(prepared, preview.parameter_sources, {
          summary: L("摘要", "Summary"),
          sourceProposal: L("本次提案填入", "Proposed"),
          sourceProposalOverrodeScope: (old) => L("发起值 " + old + " → 本次提案", "Launch value " + old + " → Proposed"),
          sourceSlotFile: (fn) => L(`绑定自文件 ${fn}`, `Bound from file ${fn}`),
          sourceSlotFileGeneric: L("绑定自前置文件", "Bound from prior file"),
          sourceSlotData: (stepLabel) => L(`绑定自「${stepLabel}」`, `Bound from "${stepLabel}"`),
          sourceScope: L("来自发起字段", "From launch field"),
          sourceConst: L("模板固定值", "Template constant"),
          sourceDefault: L("参数默认值", "Default value"),
          sourceUnknown: L("来源未记录", "Source unknown"),
        });
    const payload = extractPreparedPayload(prepared);
    const summaryText = typeof prepared.summary === "string" ? prepared.summary.trim() : "";
    if (summaryText && !(rows.length === 1 && !rows[0].name && rows[0].value.trim() === summaryText)) {
      const box = el("div", sec);
      box.className = "agent-summary";
      el("span", box, L("助手提炼摘要", "Assistant summary")).className = "agent-summary-label";
      el("p", box, summaryText);
    }
    if (rows.length) {
      const dl = el("dl", sec);
      dl.className = "preview-params";
      for (const r of rows) {
        const dt = el("dt", dl);
        dt.className = "param-head";
        el("span", dt, r.label);
        if (r.sourceLabel) {
          const tag = el("span", dt, r.sourceLabel);
          tag.className = "source-tag " + (r.sourceOrigin === "proposal" ? "is-proposal" : "is-bound");
        }
        const dd = el("dd", dl);
        if (r.name && preview.previous_values?.[r.name] !== undefined)
          el("small", dd, L("上次预览 ", "Previous preview ") + view(preview.previous_values[r.name]) + " → ");
        if (r.content !== undefined) {
          el("span", dd, r.value);
          if (r.unit) {
            const unit = el("span", dd, r.unit);
            unit.className = "param-unit";
          }
          const fd = el("details", dd);
          el("summary", fd, L("查看文件内容", "View file content"));
          if (!renderStructuredValue(fd, r.content, false, true)) {
            el("pre", fd, view(r.content));
          }
        } else if (r.name && Object.hasOwn(payload, r.name) && renderStructuredValue(dd, payload[r.name], false, true)) {
          // Structured preview rendered directly inside dd.
        } else {
          el("span", dd, r.value);
          if (r.unit) {
            const unit = el("span", dd, r.unit);
            unit.className = "param-unit";
          }
        }
      }
    } else {
      const fallback = prepared.after ?? prepared.change ?? prepared.proposal ?? prepared.summary ?? {};
      if (!renderStructuredValue(sec, fallback, false, true)) el("pre", sec, view(fallback));
    }
    if (preview.prior_executions?.count)
      details(sec, L("此前写入记录", "Prior Write History"), preview.prior_executions);
    const args = () => ({
      ...orderRef(),
      step: preview.step,
      revision: data.revision,
      preview_digest: preview.preview_digest,
    });
    action(
      sec,
      L("确认执行", "Confirm & Execute"),
      "app_confirm_action",
      () => ({ ...args(), op: "confirm" }),
      true,
    );
    if (step && !step.step_auto_active && keepStepOpen(step, preview)) {
      const grant = el("details", sec);
      el("summary", grant, L("在本步骤批量执行", "Batch execution for this step"));
      el("p", grant, L("后续写入可在这一步内直接执行。可随时撤销，离开本步后授权失效。",
        "Subsequent writes in this step may run without another prompt. Revoke anytime. The grant expires when you leave this step."));
      action(grant, L("确认执行并授权本步后续写入", "Execute and authorize further writes in this step"),
        "app_confirm_action", () => ({ ...args(), op: "confirm", auto_step: true }));
    }
    const editable: string[] | undefined = prepared.editable;
    if (!editable || editable.length) {
      const d = el("details", sec);
      el("summary", d, L("调整业务参数", "Adjust Parameters"));
      const values = prepared.proposal ?? prepared.after ?? prepared.change ?? {};
      const proposal = editable
        ? Object.fromEntries(
            editable.filter((k) => k in values).map((k) => [k, values[k]]),
          )
        : values;
      const readProposal = parameterEditor(d, prepared, proposal);
      action(d, L("更新预览", "Update Preview"), "app_confirm_action", () => ({
        ...args(),
        op: "edit",
        proposal: readProposal(),
      }));
    }
  }
  const pending = frozen
    ? [frozen]
    : (data.unresolved_receipts ?? []).filter((p: Data) => p.status === "unresolved");
  for (const p of pending) {
    const sec = section(L("回执待核实", "Receipt Pending Verification"));
    el("p", sec, p.message || p.request);
    const args = () => ({ ...orderRef(), step: p.step, request_id: p.request });
    action(sec, L("查回执", "Check Receipt"), "reconcile_action", args);
    const outcome = el("select", el("label", sec, L("核实结论", "Verification Result")));
    for (const [val, text] of [
      ["confirmed_done", L("已执行", "Applied")],
      ["confirmed_not_applied", L("未执行", "Not Applied")],
    ])
      el("option", outcome, text).value = val;
    const note = field(sec, L("核实依据", "Evidence / Notes"));
    action(sec, L("登记人工核实结论", "Record Manual Verification"), "app_confirm_action", () => ({
      ...args(),
      op: "resolve",
      outcome: outcome.value,
      note: note.value,
      revision: data.revision,
    }));
  }
}
function outcomeLabels(outcome?: OrderOutcome) {
  const labels: Record<OutcomeFlag, string> = {
    provisional: L("含暂用待补原件", "Includes provisional files"),
    unresolved: L("外部回执未决", "External receipt unresolved"),
    protocol_error: L("含协议错误回执", "Includes protocol error receipt"),
    early_close: L("提前结束", "Closed early"),
    no_original: L("无交付原件", "No original files delivered"),
    fallback: L("含自述替代", "Includes self-reported evidence"),
    skipped: L("含跳过步骤", "Includes skipped steps"),
  };
  return outcomeNotes(outcome, key => labels[key], text => L("子单 · ", "Sub-order · ") + text);
}
function showOutcome(parent: Element, order: Data) {
  const outcome = order.outcome;
  if (outcome?.endpoint) el("p", parent, outcome.endpoint);
  if (order.external_unadopted_count)
    el("p", parent, L("回执待核对，请勿重复执行。", "Review the saved receipt. Do not resend.")).className = "notice";
  const notes = outcomeLabels(outcome);
  if (order.external_error_count)
    notes.push(L("已采纳的协议异常写入回执 · ", "Adopted write receipts with protocol errors · ") + order.external_error_count);
  if (notes.length)
    el("p", parent, notes.join(" · ")).className = hasProtocolError(outcome) || order.external_error_count ? "notice" : "";
}
function fileRequirements(row: Element, step: Data) {
  if (!step.expected_files?.length) return;
  const names = describeFiles(step.expected_files, L(" 或 ", " or "), L("、", ", "), L("任意 1 份真实原件", "any original file"));
  el("p", row, L("必交 · ", "Required · ") + names);
  if (step.expected_files.length > 1)
    el("small", row, L("每项各需一份独立原件。", "Provide a distinct original file for each requirement."));
}
function receiptLabel(r: Data) {
  const state = r.adopted ? L("已采纳回执", "Adopted receipt") : L("收到回执，未采纳", "Receipt received, not adopted");
  const stale = r.stale_upstream && L(`上游变更前的历史回执（修订 #${r.baseline_revision} 之前）`, `Historical receipt before revision #${r.baseline_revision}`);
  return [r.protocol_error && L("MCP 工具报错", "MCP tool error"), state, r.connector_tool, r.recorded_at, stale,
    r.newer_receipt_id && L("同一查询有新回执 ", "Newer receipt ") + r.newer_receipt_id, r.receipt_id, r.http_status != null && "HTTP " + r.http_status,
    r.truncated && L("仅保存部分内容", "Partial body stored")].filter(Boolean).join(" · ");
}
function readRef() {
  return { ...orderRef(), ...(data.snapshot_revision != null ? { revision: data.snapshot_revision } : {}) };
}
function readFile(file: Data, offset = 0, sheet = 0) {
  return { ...readRef(), filename: file.filename, sha256: file.sha256, offset, sheet };
}
function fileButton(row: Element, file: Data) {
  const label = file.generated_summary ? L("查看系统摘要 ", "View generated summary ") : L("查看 ", "View ");
  action(row, label + file.filename, "get_order", () => readFile(file), false, false);
}
function receiptSelection(row: Element, step: Data) {
  const pending: Data[] = (step.receipts ?? []).filter((r: Data) => !r.adopted && r.transport_status === "received");
  if (!pending.length) return;
  const requests = new Set(pending.filter(r => r.kind === "action" && r.request_id && !r.stale_upstream)
    .map(r => r.request_id));
  for (const request_id of requests)
    action(row, L("只读查回执 · ", "Check receipt · ") + request_id, "reconcile_action",
      () => ({ ...orderRef(), step: step.id, request_id }));
  const select = el("details", row);
  el("summary", select, L("核对并采纳回执", "Review and adopt receipts"));
  const checkbox = (parent: Element, text: string) => {
    const label = el("label", parent);
    label.className = "choice";
    const input = el("input", label);
    input.type = "checkbox";
    el("span", label, text);
    return input;
  };
  const choices = pending.map(r => checkbox(select, (r.capability_title || r.handler) + " · " + receiptLabel(r)));
  const summary = field(select, L("阶段结论与待核实项", "Conclusion and open questions"), "", true);
  const warning = el("div", select);
  warning.hidden = true;
  const reuse = checkbox(warning, L("确认沿用历史回执", "Reuse historical receipts"));
  const note = field(warning, L("沿用说明", "Reason for reuse"));
  for (const input of choices) input.onchange = () => {
    warning.hidden = !pending.some((r, i) => (r.stale_upstream || r.newer_receipt_id) && choices[i].checked);
    reuse.checked = false;
  };
  const adopt = (keep_open: boolean) => {
    const receipt_ids = pending.filter((_, i) => choices[i].checked).map(r => r.receipt_id);
    if (!receipt_ids.length) throw new Error(L("请先选择已核对的回执", "Select a reviewed receipt first"));
    if (!warning.hidden && !reuse.checked) throw new Error(L("请先确认是否沿用历史回执", "Confirm reuse of historical receipts first"));
    return { ...orderRef(), step: step.id, revision: data.revision, receipt_ids, keep_open,
      ...(summary.value.trim() ? { summary: summary.value.trim() } : {}),
      ...(!warning.hidden ? { confirm_stale_receipt: true, ...(note.value.trim() ? { stale_receipt_note: note.value.trim() } : {}) } : {}) };
  };
  action(select, L("采纳并结束本步", "Adopt and finish step"), "submit_step", () => adopt(false), true);
  action(select, L("采纳，继续在本步加一行", "Adopt and keep open"), "submit_step", () => adopt(true));
}
function filePreview(file: Data) {
  const sec = section(file.filename);
  if (file.binary || file.content_base64 != null) {
    el("p", sec, L("二进制原件可在成果流网页下载。", "Download binary artifacts from the Pulla web UI."));
    return;
  }
  if (file.sheets?.length) {
    const picker = el("select", el("label", sec, L("工作表", "Sheet")));
    for (const name of file.sheets) el("option", picker, name).selected = name === file.sheet;
    picker.onchange = () => void call("get_order", readFile(file, 0, picker.selectedIndex), picker.value);
    const window = (offset: number, column: number, find = file.find) =>
      ({ ...readFile(file, offset, picker.selectedIndex), column, find: find || "" });
    const query = field(sec, L("在本表所有列查找", "Find across the sheet"), file.find || "");
    action(sec, L("查找", "Find"), "get_order", () => window(0, 0, query.value), false, false);
    if (file.offset || file.column || file.find)
      action(sec, L("回到表首", "Reset sheet"), "get_order", () => window(0, 0, ""), false, false);
    if (file.next_offset != null)
      action(sec, L("下一页", "Next rows"), "get_order", () => window(file.next_offset, 0), false, false);
    if (file.column)
      action(sec, L("前一组列", "Previous columns"), "get_order", () => window(file.offset, Math.max(0, file.column - 40)), false, false);
    if (file.next_column != null)
      action(sec, L("更多列", "More columns"), "get_order", () => window(file.offset, file.next_column), false, false);
    el("p", sec, L("起始列 ", "First column ") + ((file.column || 0) + 1));
    el("pre", sec, file.rows.map((r: string[], i: number) => [file.row_numbers?.[i] ?? i + 1, ...r].join("\t")).join("\n")).className = "table-preview";
    if (file.truncated) el("p", sec, L("仅预览部分行列，完整原件请到网页下载。", "Partial preview. Download the original in Pulla."));
  } else {
    el("pre", sec, file.content_text ?? file.text);
    if (file.offset > 0)
      action(sec, L("回到开头", "First page"), "get_order", () => readFile(file), false, false);
    if (file.next_offset != null)
      action(sec, L("继续读取", "Next page"), "get_order", () => readFile(file, file.next_offset), false, false);
  }
}
function order() {
  const sep = L("、", ", ");
  if (data.view === "process" || data.view === "updates") {
    el("h1", main, data.subject || data.title);
    el("small", main, data.view === "updates" ? L("归档后补充 · 只读", "Follow-up · Read only") : L("办理过程 · 只读", "Activity · Read only"));
    if (data.dialogue === "unavailable") el("p", main, L("未留存来源对话", "No source chat available"));
    if (data.view === "process" && data.tool_records === "unavailable") el("p", main, L("没有可共享的工具记录", "No shareable tool records"));
    for (const entry of data.items) {
      const item = el("article", main);
      el("small", item, [entry.created_at, entry.step, entry.name || entry.action || entry.role,
        entry.representation === "summary" && L("摘要", "Summary")].filter(Boolean).join(" · "));
      if (entry.text) el("p", item, entry.text);
      if (entry.role !== "user" && entry.role !== "assistant") details(item, L("查看记录", "View record"), entry);
    }
    const page = (offset: number) => ({ ...orderRef(), view: data.view, offset, limit: data.limit, ...(data.step ? { step: data.step } : {}) });
    if (data.previous_offset != null) action(main, L("上一页", "Previous page"), "search_archive", () => page(data.previous_offset), false, false);
    if (data.next_offset != null) action(main, L("下一页", "Next page"), "search_archive", () => page(data.next_offset), false, false);
    action(main, L("返回归档", "Back to archive"), "search_archive", orderRef, false, false);
    return;
  }
  if (data.items) {
    if (!data.items.length) el("p", main, L("没有找到符合条件的成果流。", "No matching resultflows."));
    for (const row of data.items) {
      const item = el("article", main), title = row.subject || row.intent || row.order_id;
      if (row.can_open === false) el("h3", item, title);
      else action(
        item, title,
        data.scope ? "get_order" : "search_archive",
        () => ({ kind: row.kind, order_id: row.order_id }),
        false,
        false,
      );
      const state = row.status === "goal_met" ? L("已归档", "Archived") : row.next || L("办理中", "In progress");
      const progress = row.total_count && (row.done_count + "/" + row.total_count);
      el("p", item, [row.owner, progress, state, row.can_open === false && L("仅可见摘要", "Summary only")].filter(Boolean).join(" · "));
      if (row.result_summary) el("p", item, row.result_summary);
      showOutcome(item, row);
    }
    const search = data.scope ? "search_orders" : "search_archive";
    const page = (offset: number) => ({ ...data.filters, offset, limit: data.limit });
    if (data.previous_offset != null) action(main, L("上一页", "Previous page"), search, () => page(data.previous_offset), false, false);
    if (data.next_offset != null) action(main, L("下一页", "Next page"), search, () => page(data.next_offset), false, false);
    return;
  }
  el("h1", main, data.subject || data.intent || L("成果流进度", "Resultflow Progress"));
  if (data.post_archive_updates) {
    const { message_count, latest_at } = data.post_archive_updates;
    action(main, L(`归档后有 ${message_count} 条补充`, `${message_count} follow-up messages`) + " · " + latest_at,
      "search_archive", () => ({ ...orderRef(), view: "updates" }), false, false);
  }
  if (data.result_conclusion) {
    el("strong", main, data.result_conclusion);
    if (data.transport_summary) el("small", main, data.transport_summary);
  } else if (data.result_summary) el("p", main, data.result_summary);
  if (data.goal_met && data.snapshot_revision == null) action(main, L("查看办理过程", "View activity"),
    "search_archive", () => ({ ...orderRef(), view: "process" }), false, false);
  if (data.external_attempt_count) el("p", main, [
    L("外部请求 ", "Requests ") + data.external_attempt_count, L("收到回执 ", "Replies ") + data.external_receipt_count,
    L("采纳 ", "Adopted ") + data.external_adopted_count,
    L("业务结果请核对原账", "Check the original system for the outcome")].join(" · "));
  for (const item of data.read_results || []) {
    if (item.error) el("p", main, item.handler + " · " + item.error);
  }
  if (data.file) filePreview(data.file);
  for (const parent of data.parent_chain || [])
    action(main, L("返回：", "Return to: ") + parent.subject, "get_order", () => ({ kind: parent.kind, order_id: parent.order_id }), false, false);
  if (data.parent_lit)
    action(main, L("子成果流已归档，继续主成果流：", "Child resultflow archived. Continue: ") + data.parent_lit.subject,
      "get_order", () => ({ kind: data.parent_lit.kind, order_id: data.parent_lit.order_id }), false, false);
  el("p", main, data.goal_met ? L("已归档", "Archived")
    : data.frozen ? L("等待核对外部回执", "Awaiting receipt reconciliation") : data.next || L("正在办理", "In Progress"));
  showOutcome(main, data);
  if (data.compact) {
    action(main, L("查看全部步骤", "View all steps") + ` (${data.progress.total})`, "get_order",
      readRef, false, false);
  } else if (data.snapshot_revision == null && !data.goal_met)
    action(main, L("刷新进度", "Refresh progress"), "get_order", orderRef, false, false);
  if (data.closed_steps?.length)
    el("p", main, L("已移出本次办理范围 · ", "Removed from this order · ") +
      data.closed_steps.map((s: Data) => s.label).join(sep));
  if (data.can_write !== false && !data.historical && !data.frozen)
    for (const s of [...(data.closed_steps ?? []), ...(data.not_reached_steps ?? [])])
      orderControl(main, L("恢复至 ", "Restore through ") + s.label, "restore", s.id);
  for (const r of data.unresolved_receipts || []) {
    const states: Record<string, string> = {
      received: L("收到回执", "Receipt received"),
      unresolved: L("结果待核对，请勿重发", "Awaiting reconciliation. Do not resend."),
      done: L("已执行", "Applied"), absent: L("未执行", "Not applied"), failed: L("执行失败", "Failed"),
    };
    const manual = r.provenance === "manual_verified" ? L(" · 人工核实", " · Manually reconciled") : "";
    el("p", main, r.request + " · " + (states[r.status] || L("结果未知", "Unknown")) + manual);
  }
  if (data.last_cascade)
    el("p", main, L("连带重置 · ", "Cascade reset · ") + data.last_cascade.cleared_labels.join(sep));
  if (data.visibility && data.can_approve && !data.goal_met) showVisibility(data.visibility);
  if (data.can_approve !== false) confirmCard();
  for (const [index, s] of (data.steps ?? []).entries()) {
    const row = el("article", main);
    el("h3", row, s.label);
    const states: Data = {
      done: L("已完成", "Done"),
      grey: L("待前序交付", "Waiting"),
      skipped: L("已跳过", "Skipped"),
      todo: L("待办理", "To Do"),
      closed: L("已收尾", "Closed"),
    };
    el(
      "span",
      row,
      s.waiting_confirm ? L("待本人确认", "Pending Confirm") : states[s.state] || s.state,
    ).className = "state";
    if (s.state === "skipped" && s.skip_reason) el("p", row, L("跳过理由 · ", "Reason for skipping · ") + s.skip_reason);
    if (s.summary) el("p", row, s.summary);
    if (s.stale_receipt_adopted) el("p", row, [L("沿用历史回执", "Historical receipt reused"), ...(s.stale_receipt_ids || []), s.stale_receipt_note].filter(Boolean).join(" · "));
    for (const r of s.receipts || []) {
      const original = r.receipt_id === data.receipt?.receipt_id ? data.receipt : r;
      if (Object.hasOwn(original, "raw_body")) {
        const body = details(row, receiptLabel(r), original.raw_body);
        const httpError = r.http_status != null && (r.http_status < 200 || r.http_status >= 300);
        body.open = !r.adopted && s.state === "todo" && !r.stale_upstream && !r.newer_receipt_id && (r.protocol_error || httpError);
      }
      else el("p", row, receiptLabel(r));
      if (!r.adopted) for (const file of r.files ?? []) fileButton(row, file);
    }
    if (s.is_fallback) el("p", row, L("自述替代", "Self-reported evidence"));
    if (s.provenance === "manual_verified") el("p", row, L("人工核对", "Manually reconciled"));
    if (s.confirmation_mode === "full_auto") el("p", row, L("全自动执行", "Full Auto"));
    if (s.confirmation_mode === "step_authorized") el("p", row, L("按本步授权执行", "Executed under step authorization"));
    if (s.sub_order) {
      const child = s.sub_order;
      el("p", row, L("子成果流 · ", "Child Resultflow · ") + (child.subject || child.sub_title || child.sub_kind));
      if (child.mode) el("small", row, child.mode === "attached"
        ? L("归档快照 r", "Archive snapshot r") + child.revision : L("自动派生", "Derived resultflow"));
      if (child.outcome) showOutcome(row, child);
      else {
        if (child.truncated) el("p", row, L("提前结束", "Closed early"));
        if (child.has_fallback) el("p", row, L("含自述替代", "Includes self-reported evidence"));
      }
      if (child.frozen) el("p", row, L("子成果流等待外部回执，请先核对。", "Child resultflow awaits an external receipt. Reconcile it first."));
      if (child.order_id && child.can_access !== false)
        action(row, L("查看子成果流", "View child resultflow"), "get_order", () => ({ kind: child.sub_kind, order_id: child.order_id,
          ...((child.mode === "attached" || data.snapshot_revision != null) && child.revision ? { revision: child.revision } : {}) }), false, false);
      else if (child.can_access === false)
        el("p", row, L("无权查阅子成果流详情。", "Child resultflow details are not accessible."));
    }
    fileRequirements(row, s);
    for (const f of s.files ?? []) fileButton(row, f);
    if (data.can_write === false || data.can_approve === false || data.historical || data.frozen || s.sub_order?.frozen) continue;
    if (s.step_open) el("p", row, L("本步已采纳 ", "Adopted in this step · ") + (s.receipt_ids?.length || 0));
    if (s.step_auto_active)
      orderControl(row, L("撤销本步批量授权", "Revoke authorization for this step"), "revoke_auto", s.id);
    if (s.state === "todo" && !s.waiting_confirm && !data.preview) {
      const caps: Data[] = s.capabilities?.length ? s.capabilities : [s];
      for (const cap of caps.filter(c => c.kind === "capture")) {
        const { proposal_schema: fields, proposal_keys: keys } = cap.action_params ?? {};
        const title = cap.title || cap.handler || s.label;
        const label = L("查询 ", "Query ") + title;
        const group = el("details", row);
        el("summary", group, label);
        if (fields?.some((f: Data) => f.type === "file" && f.required)) {
          el("p", group, L("需要文件参数，请在网页中选择文件或交给助手。", "Provide the required file in Pulla or via your agent."));
          continue;
        }
        if (!fields && keys?.length) el("small", group, keys.join(", "));
        const read = fields?.length || keys?.length ? parameterEditor(group, { parameters: fields }, {}) : () => ({});
        action(group, L("发起查询", "Run query"), "submit_step", () => ({
          ...orderRef(), revision: data.revision, step: s.id, ...(cap.handler ? { handler: cap.handler } : {}), proposal: read(),
        }));
      }
      if (s.ready_reads?.length > 1) {
        const n = s.ready_reads.length;
        action(row, L(`一并读取 ${n} 个未查来源`, `Read ${n} remaining sources together`), "submit_step",
          () => ({ ...orderRef(), revision: data.revision, step: s.id, reads: s.ready_reads }));
      }
      receiptSelection(row, s);
    }
    if (s.step_open && !data.preview)
      orderControl(row, L("本步已齐，去下一步", "Finish with adopted materials"), "complete", s.id);
    if (s.waiting_confirm && s.kind !== "action")
      orderControl(row, L("确认步骤交付", "Confirm Deliverable"), "confirm", s.id);
    const more = el("details", row);
    el("summary", more, L("调整步骤", "Manage step"));
    if (["done", "skipped"].includes(s.state) || s.waiting_confirm) {
      const locked = data.steps.slice(index + 1).find((later: Data) => later.locks_upstream || later.state === "pending");
      if (locked) el("p", more, L(`下游「${locked.label}」已有外部写入，不能重做上游步骤。`,
        `Cannot redo an earlier step after an external write in “${locked.label}”.`));
      else if (!data.compact || s.state !== "skipped")
        orderControl(more, L("重做此步骤", "Redo Step"), "redo", s.id);
    }
    if (s.state === "todo" && data.current?.step === s.id) {
      if (s.optional) orderControl(more, L("跳过可选步骤", "Skip Optional Step"), "skip", s.id);
      else {
        const skip = el("details", more);
        el("summary", skip, L("跳过必经步骤", "Skip required step"));
        el("p", skip, L("跳过后将继续办理，理由会保留在成果流中。", "The resultflow will move on and keep your reason."));
        const reason = field(skip, L("跳过理由（必填）", "Reason for skipping (required)"), "", true);
        orderControl(skip, L("确认跳过", "Confirm skip"), "skip", s.id, () => {
          const text = reason.value.trim();
          if (!text) throw new Error(L("请填写跳过理由", "Enter a reason for skipping"));
          return { allow_required: true, reason: text };
        });
      }
    }
    if (s.state === "todo" && !data.goal_met && data.current?.can_close_from_here) {
      if (s.can_close_without_write) {
        const stop = el("details", row);
        el("summary", stop, L("不执行这笔，保留已核结果", "Finish without sending this request"));
        el("p", stop, L("保留此前交付，移除此步及后续步骤并归档。", "Keep prior deliverables and archive without this and later steps."));
        orderControl(stop, L("确认收尾", "Confirm and close"), "close", s.id);
      } else orderControl(more, L("从此步截断收尾", "Close from Here"), "close", s.id);
    }
    if (more.childElementCount === 1) more.remove();
  }
  if (data.can_write !== false) {
    const d = el("details", main);
    el("summary", d, L("修改成果标题", "Rename Deliverable"));
    const input = field(d, L("成果标题", "Deliverable Title"), data.subject);
    orderControl(d, L("保存标题", "Save Title"), "rename", undefined, () => ({
      subject: input.value,
    }));
  }
  if (data.goal_met && data.snapshot_revision == null && !data.historical) {
    const sec = section(L("承接新成果流", "Continue with New Resultflow"));
    const intent = field(sec, L("新成果流意图", "New Resultflow Intent"));
    const kind = field(sec, L("目标模板标识", "Target Template ID"), data.kind),
      scope = field(sec, L("发起字段", "Launch Fields"), "{}", true);
    const id = randomId();
    orderControl(sec, L("基于此成果流发起", "Start Follow-up Resultflow"), "continue", undefined, () => ({
      target_kind: kind.value,
      intent: intent.value,
      scope: jsonInput(scope),
      request_id: id,
    }));
  }
}
function showVisibility(visibility: string) {
  const who = visibility === 'private'
    ? L('私密归档：仅办理人和有权查看的总管理员', 'Private archive: only the owner and authorized super admins')
    : L('企业归档：有模板使用权的成员', 'Enterprise archive: members with template access');
  el('p', main, who + L('可查阅原件，以及来源会话（如有）的全部用户与助手正文，包括发起前和归档后的内容。',
    ' can read originals and all user and assistant messages in the source chat, if any, including messages before launch and after archiving.'));
}
function template() {
  const sep = L("、", ", ");
  el("h1", main, data.title || data.draft?.title || L("成果流模板草稿", "Resultflow Template Draft"));
  el("p", main, L("草稿修订 ", "Draft Rev ") + data.draft_no);
  if (data.draft?.visibility) showVisibility(data.draft.visibility);
  if (data.draft_diff) {
    const diff = data.draft_diff;
    const changes = section(L("相比已发布版本 v", "Changes since v") + data.current_version);
    const showFields = (fields: Data[]) => fields.map(f => f.field + " · " + view(f.before) + " → " + view(f.after)).join("\n");
    if (diff.meta.length || diff.order.length)
      el("pre", changes, showFields([...diff.meta, ...diff.order]));
    for (const s of diff.added) details(changes, L("新增 · ", "Added · ") + s.label, s);
    for (const s of diff.removed) details(changes, L("移除 · ", "Removed · ") + s.label, s);
    for (const s of diff.changed) details(changes, L("修改 · ", "Changed · ") + s.label, showFields(s.fields));
  }
  if (data.friction) details(main, L("办理统计", "Usage statistics"), data.friction);
  if (data.binding_help) details(main, L("参数绑定提示", "Parameter binding help"), data.binding_help);
  for (const s of data.draft?.slots ?? []) {
    const row = el("article", main);
    el("h3", row, s.label);
    fileRequirements(row, s);
    const tools = (s.capabilities ?? [s]).map((c: Data) => c.connector_tool).filter(Boolean);
    if (tools.length) el("small", row, tools.join(sep));
  }
  const sec = section(L("发布检查", "Publish Check"));
  if (data.issues?.length) for (const i of data.issues) el("p", sec, i.message);
  else el("p", sec, L("已具备发布条件", "Ready to publish"));
  for (const warning of data.warnings ?? []) el("p", sec, warning.message);
  const args = () => ({ template_id: data.id, draft_no: data.draft_no });
  if (data.draft?.routes?.length) {
    const route = el("select", el("label", sec, L("预演路线", "Rehearsal Route")));
    if (data.draft.routes.length > 1) el("option", route, L("选择路线", "Choose a route")).value = "";
    for (const r of data.draft.routes)
      el("option", route, r.label || r.id).value = r.id;
    if (data.rehearsal) route.value = data.rehearsal.route;
    action(sec, L("在线预演", "Run Rehearsal"), "app_publish_template", () => ({
      ...args(),
      op: "rehearse",
      route: route.value,
    }));
  }
  if (data.ready && !data.publication && (!data.current_version || data.pending_publication))
    action(
      sec,
      L("确认发布新版本", "Publish New Version"),
      "app_publish_template",
      () => ({ ...args(), op: "publish" }),
      true,
    );
  if (data.publication) el("p", sec, L("已发布 v", "Published v") + data.publication.version);
  if (data.rehearsal) {
    const demo = data.rehearsal,
      area = section(L("预演进度", "Rehearsal Progress"));
    el("p", area, demo.goal_met ? L("预演完成", "Rehearsal complete") : demo.next || L("预演中", "Rehearsal in progress"));
    const states: Data = {
      done: L("已完成", "Done"),
      todo: L("待办理", "To Do"),
      grey: L("待前序交付", "Waiting"),
      skipped: L("已跳过", "Skipped"),
    };
    for (const s of demo.steps) {
      el("p", area, s.label + " · " + (states[s.state] || s.state));
      if (s.state !== "todo") continue;
      const trial = (op: string, label: string, fields: Data = {}) =>
        action(area, label, "app_publish_template", () => ({
          ...args(), op: "rehearse", route: demo.route,
          trial: { op, order_id: demo.order_id, step: s.id, revision: demo.revision, ...fields },
        }));
      if (demo.frozen) {
        trial("reconcile", L("核对模拟回执", "Reconcile simulated receipt"), { request_id: demo.frozen.request });
      } else if (demo.preview) {
        details(area, L("模拟写入预览", "Simulated write preview"), demo.preview.prepared);
        trial("submit", L("模拟执行", "Simulate write"), { token: demo.preview.token });
      } else if (s.waiting_confirm) {
        trial("confirm", L("模拟确认交付", "Simulate confirmation"));
      } else if (s.kind === "sub_order") {
        trial("sub-order", L("模拟子单归档", "Simulate sub-order completion"));
      } else {
        const receipts = (s.receipts || []).filter((r: Data) => !r.adopted && r.transport_status === "received");
        if (receipts.length) {
          details(area, L("模拟回执", "Simulated receipts"), receipts);
          trial("complete", L("采纳模拟回执并完成本步", "Adopt simulated receipts and finish"), {
            receipt_ids: receipts.map((r: Data) => r.receipt_id), simulate_supplements: true,
          });
        }
        const capabilities = s.capabilities?.length ? s.capabilities : [s];
        for (const c of capabilities) {
          if (receipts.some((r: Data) => r.handler === c.handler) || (receipts.length && capabilities.length === 1)) continue;
          const label = c.title || c.handler || s.label;
          const fields = c.handler ? { handler: c.handler } : {};
          if (c.kind === "action") trial("prepare", L("预演写入 · ", "Preview write · ") + label, fields);
          else if (c.kind === "capture") trial("capture", L("模拟读取 · ", "Simulate read · ") + label, fields);
          else trial("deliver", L("模拟交付 · ", "Simulate delivery · ") + label);
        }
      }
    }
  }
}
function admin() {
  if (data.connector_only) {
    el("h1", main, data.title || data.name);
    details(main, L("专用 MCP 源", "Connector MCP source"), data.tool || data.tools).open = true;
  } else if (data.mode === "skill_review") {
    el("h1", main, data.title || L("企业技能审核", "Enterprise Skill Review"));
    if (data.items) {
      if (!data.items.length) el("p", main, L("暂无待审核投稿。", "No pending skill submissions."));
      for (const i of data.items)
        action(
          main,
          i.title || i.name,
          "skill_review_queue",
          () => ({ submission_id: i.id }),
          false,
          false,
        );
      return;
    }
    el("p", main, data.actor + " · " + data.target_name);
    el("pre", main, data.diff || data.body);
    if (data.status === "pending") {
      const note = field(main, L("审核意见", "Review Note"));
      for (const [op, label] of [
        ["approve", L("通过发布", "Approve & Publish")],
        ["reject", L("退回", "Reject")],
      ])
        action(
          main,
          label,
          "app_admin_action",
          () => ({
            op,
            submission_id: data.id,
            preview_digest: data.preview_digest,
            note: note.value,
          }),
          op === "approve",
        );
    } else el("p", main, data.status === "approved" ? L("已发布", "Published") : L("已处理", "Processed"));
  } else {
    el("h1", main, data.name || L("企业连接器", "Enterprise Connectors"));
    if (data.probe) details(main, L("测试环境探针回包", "Test environment probe response"), data.probe).open = true;
    if (data.batch) details(main, L("批量保存结果", "Batch save results"), data.batch).open = true;
    if (data.trial?.passed) {
      el("p", main, L("仅通过测试环境。成员使用需绑定并发布模板。", "Test environment only. Member access requires a published template binding."));
      for (const b of data.trial.visible_bindings || []) el("p", main, b.title + " / " + b.step);
    }
    if (data.trial) details(main, L("试跑请求与回执", "Trial Request & Receipt"), data.trial).open = true;
    for (const c of data.connectors ?? [])
      action(
        main,
        c.name,
        "connector_manage",
        () => ({ op: "get", connector_id: c.id }),
        false,
        false,
      );
    if (data.connectors?.length === 0) el("p", main, L("暂无企业连接器。", "No enterprise connectors yet."));
    if (data.credential_fields?.length && !data.credentials.test?.configured)
      link(el("p", main), data.web_url, L("前往 Pulla 安全录入测试凭证", "Configure test credentials in Pulla"));
    if (data.warning) el("p", main, data.warning);
    if (data.needs_test) el("p", main, L("副本待试跑 · 修改项 ", "Copy needs a test · Changed fields ") + data.changed_fields.join(", "));
    for (const c of data.capabilities ?? []) {
      const sec = section(c.title || c.name);
      const protocol = { mcp_sealed: "MCP", http_declarative: "HTTP", python_isolated: "Python" }[String(c.driver)];
      const trial = c.verified_at
        ? L("上次有效试跑 ", "Last verified trial ") + c.verified_at
        : L("待试跑", "Trial needed");
      el("small", sec, [protocol || c.driver, c.target, trial, c.http_status && "HTTP " + c.http_status].filter(Boolean).join(" · "));
      el("p", sec, c.description || c.name);
      if (c.param_schema?.length) details(sec, L("参数说明", "Parameters Schema"), c.param_schema);
      action(sec, L("查看我上次的试跑", "My last test run"), "connector_manage", () => ({
        op: "last_trial", connector_id: data.id, capability_name: c.name,
      }), false, false);
      const typed = c.param_schema?.length && !c.param_schema.some((f: Data) => f.type === "file");
      const values = Object.fromEntries((c.param_schema || []).filter((f: Data) => f.default != null)
        .map((f: Data) => [f.name, f.default]));
      const getValues = typed ? parameterEditor(sec, { parameters: c.param_schema }, values) : null;
      const raw = el("details", sec);
      el("summary", raw, L("使用 JSON 测试参数", "Use JSON test parameters"));
      raw.open = !typed;
      const args = field(raw, L("展开时使用以下参数", "While open, use these values"), view(values), true);
      action(sec, L("测试环境试跑", "Run in Test Env"), "app_admin_action", () => ({
        op: "test",
        connector_id: data.id,
        name: c.name,
        parameters: getValues && !raw.open ? getValues() : jsonInput(args),
        preview_digest: c.preview_digest,
      }));
    }
  }
}
function render() {
  main.replaceChildren();
  if (data.templates) {
    el("h1", main, L("成果流模板", "Resultflow templates"));
    if (!data.templates.length) el("p", main, L("暂无可见模板。", "No templates available."));
    for (const t of data.templates)
      action(main, t.title || t.kind, "template_insights", () => ({ template_id: t.id }), false, false);
  } else if (data.trial && !data.mode && !data.draft) details(main, L("试跑请求与回执", "Trial Request & Receipt"), data.trial).open = true;
  else if (data.mode || data.connector_only) admin();
  else if (data.draft) template();
  else order();
  if (data.web_url) {
    const footer = el("section", main);
    link(footer, data.web_url, L("在 Pulla 网页查看", "Open in Pulla Web"));
  }
}
void host
  .connect((r) => {
    try {
      data = result(r);
      status.textContent = "";
      render();
    } catch (e) {
      showError(e);
    }
  }, () => { status.textContent = L("正在加载…", "Loading…"); })
  .catch(showError);
