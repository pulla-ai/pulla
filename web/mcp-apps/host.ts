// The four file cards use a small subset of SEP-1865. Keep SDK types at build time so
// each self-contained document fits in a tool response without a shared script or CDN.
import type {
  McpUiHostContext,
  McpUiInitializeResult,
  McpUiHostCapabilities,
} from "@modelcontextprotocol/ext-apps";

export type Data = Record<string, any>;
export type Result = {
  structuredContent?: Data;
  content?: { type: string; text?: string }[];
  isError?: boolean;
};

export function isCardEn(): boolean {
  try {
    const saved = localStorage.getItem("pulla_locale");
    if (saved === "en" || saved === "zh") return saved === "en";
  } catch {}
  const lang = (typeof navigator !== "undefined" && navigator.language) || "zh";
  return !lang.toLowerCase().startsWith("zh");
}

export function cardMsg(zh: string, en: string): string {
  return isCardEn() ? en : zh;
}

export function applyHostStyleVariables(context: McpUiHostContext) {
  if (context.theme) document.documentElement.style.colorScheme = context.theme;
  for (const [name, value] of Object.entries(context.styles?.variables ?? {})) {
    if (name.startsWith("--") && typeof value === "string")
      document.documentElement.style.setProperty(name, value);
  }
}

export class CardHost {
  private id = 0;
  private origin = "*";
  private caps: McpUiHostCapabilities = {};
  private pending = new Map<
    number,
    {
      resolve: (value: Data) => void;
      reject: (e: Error) => void;
      timer: number;
    }
  >();
  private send(payload: Data) {
    window.parent.postMessage({ jsonrpc: "2.0", ...payload }, this.origin);
  }
  private request(method: string, params: Data): Promise<Data> {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id);
        reject(
          new Error(
            cardMsg(
              "宿主响应超时，请先刷新查看操作结果。",
              "Host response timed out. Refresh to check the result.",
            ),
          ),
        );
      }, 60000);
      this.pending.set(id, { resolve, reject, timer });
      this.send({ id, method, params });
    });
  }
  async connect(onResult: (r: Result) => void, onInput: () => void) {
    if (window.parent === window)
      throw new Error(
        cardMsg(
          "请在支持 MCP Apps 的个人 Agent 中打开此卡片。",
          "Open this card inside an MCP Apps-compatible personal agent.",
        ),
      );
    window.addEventListener("message", (event) => {
      const msg = event.data;
      if (
        event.source !== window.parent ||
        (this.origin !== "*" && event.origin !== this.origin) ||
        msg?.jsonrpc !== "2.0"
      )
        return;
      if (msg.id != null && !msg.method) {
        const pending = this.pending.get(msg.id);
        if (!pending) return;
        if (this.origin === "*" && event.origin !== "null")
          this.origin = event.origin;
        clearTimeout(pending.timer);
        this.pending.delete(msg.id);
        if (msg.error) pending.reject(new Error(msg.error.message));
        else pending.resolve(msg.result || {});
      } else if (msg.method === "ping" && msg.id != null)
        this.send({ id: msg.id, result: {} });
      else if (msg.method === "ui/notifications/tool-input") onInput();
      else if (msg.method === "ui/notifications/tool-result")
        onResult(msg.params);
      else if (msg.method === "ui/notifications/host-context-changed")
        applyHostStyleVariables(msg.params);
      else if (msg.method === "ui/resource-teardown")
        this.send({ id: msg.id, result: {} });
    });
    const result = (await this.request("ui/initialize", {
      protocolVersion: "2026-01-26",
      appInfo: { name: "pulla-cards", version: "__PULLA_VERSION__" },
      appCapabilities: {},
    })) as McpUiInitializeResult;
    this.caps = result.hostCapabilities ?? {};
    applyHostStyleVariables(result.hostContext ?? {});
    this.send({ method: "ui/notifications/initialized", params: {} });
    let previousHeight = 0;
    new ResizeObserver(() => {
      const height = Math.ceil(document.body.getBoundingClientRect().height);
      if (height !== previousHeight) {
        previousHeight = height;
        this.send({
          method: "ui/notifications/size-changed",
          params: { height },
        });
      }
    }).observe(document.body);
  }
  getHostCapabilities() {
    return this.caps;
  }
  callServerTool(name: string, args: Data, meta?: Data): Promise<Result> {
    return this.request("tools/call", {
      name: "pulla_" + name,
      arguments: args,
      ...(meta ? { _meta: meta } : {}),
    });
  }
  openLink(url: string) {
    return this.request("ui/open-link", { url });
  }
  updateModelContext(text: string) {
    return this.request("ui/update-model-context", {
      content: [{ type: "text", text }],
    });
  }
  sendMessage(text: string) {
    return this.request("ui/message", {
      role: "user",
      content: [{ type: "text", text }],
    });
  }
}
