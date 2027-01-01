# 企业连接器

在 **企业管理 → 企业连接器** 建立系统并声明测试与生产地址。系统下的每项能力约定业务输入和默认交付文件，成果流（Resultflow）步骤可以约定多份原件。模板设计者可以把验证过的能力绑定到成果流步骤，办理人按模板提交材料或确认写入。

## 接入与试跑

- 有 MCP 地址时，打开「管理连接器 MCP 源」，选择 Streamable HTTP、SSE 或 stdio，连接并同步工具。选中一个工具即可预填名称、读写类型和业务参数。专用源保存在独立的连接器目录，原有登记会随升级自动迁移。日常对话仍从企业 MCP 池订阅服务。HTTP 源支持固定业务请求头，可选择系统并用 `auth_schema` 将凭证字段映射到请求头，例如 `[{"key":"token","header":"X-Token"}]`。需要 Bearer 时可以只声明 `{"key":"token"}`。本地模式下，专用 stdio 源由宿主启动，工作目录为 `<data>/sealed-mcp/<服务名>`。它以服务账号的操作系统权限运行，适合管理员信任的命令。子进程接收 `PATH` 和显式映射的环境变量，例如 `[{"key":"token","env":"ERP_TOKEN"}]`。完成、取消或超时会回收进程组。Docker 模式使用独立运行容器，需要可用的运行镜像。
- 有 cURL、旧脚本或接口文档时，可从「接入新系统」或已有系统的「打开接入对话」进入工作台，上传材料，或直接在能力编辑器中编写。Agent 可创建系统、声明凭证字段、封装能力及试跑。管理员在对话的加密录入卡中保存密钥。测试与生产分别填写。已粘贴到对话的测试密钥建议轮换。
- 只有后台账号时，开启「云电脑探路」和「内置浏览器」，由本人处理账号登录与二次验证。随后可让助手参考已授权业务页面的接口结构编写能力。
- 在「试跑」填写样例业务输入。调试面板给出请求实际访问的 URL、方法、状态码、耗时、脚本输出和错误位置。写能力会真实调用测试系统。更改公共脚本后，引用该系统的能力需要重新验证。

接入工作台按系统组织对话，每位管理员只能看到自己的接入对话。切换「当前系统」会回到该系统最近的对话。「历史对话」按首条消息和时间列出当前系统下的对话。「新对话」保留当前系统，另开一场对话。要接入其他系统，在系统菜单选择「＋ 接入新系统」，建好后当前对话会自动关联。切换系统不会挪动已有的对话和文件。

具有连接器管理权限的模板设计者也可在设计台中就地创建、试跑，再将能力绑定到当前草稿的指定步骤。普通模板设计者可以选用已开放的能力。

## 能力、参数与凭证

`capture` 读取数据，`action` 提交写入。支持 `http_declarative`、`mcp_sealed` 和 `python_isolated`。通过 `param_schema` 定义输入类型和必填项，在模板中绑定固定值、启动输入、前序文件或执行时参数。HTTP URL、请求头和 JSON 正文支持 `${order_no}` 等业务引用。`${cred.token}` 引用系统声明的某个共享或个人凭证字段，实际请求时由执行端注入。声明式能力和 Python 代理共用主机白名单。

共享字段列在 `credential_fields`；个人字段列在 `personal_credential_fields`，由本人在「我的设置 → 系统凭证」填写。两组字段需使用不同名称。试跑使用当前管理员的测试凭证，正式执行使用办理人本人的生产凭证。管理工具只返回配置状态。源码、公共脚本和导出包中使用字段引用。

连接器默认仅连接证书有效的 HTTPS 主机。内网 HTTP、自签名 TLS 各有独立的系统开关，只对该系统白名单内的主机生效。请直接配置最终 URL，重定向会终止请求。`spec.timeout_seconds` 默认 25 秒，可以设置为 5 至 120 之间的整数。HTTP 响应和隔离脚本的结构化回执各限 16 MiB。MCP 的 16 MiB 上限按整条消息计算，包含 Base64 和 JSON 封装。

## Python 接口

脚本读取业务参数用 `payload["order_no"]`。入口为 `def capture(payload, ctx)` 或 `def execute(payload, ctx)`。系统公共脚本 `common_source` 内的函数通过 `from common import login` 等语句引用。可正常使用 Python 标准库（如 `json`、`base64`、`hashlib`、`re`、`time`、`uuid`、`xml`、`urllib.parse` 等），子进程在清空宿主环境变量的隔离进程中运行，凭据仅留在宿主 RPC 桥中不进入子进程。使用 `print()` 查看试跑日志，日志上限 32 KiB。

| 方法 | 行为 |
| --- | --- |
| `ctx.http(method, url, *, headers=None, params=None, json=None, body=None, files=None, data=None, raw=False, use_credentials=True)` | 返回 `status`、`ok`、`data`（解析所得 JSON）、`text` 和 `headers`。`raw=True` 或二进制响应会提供 `content_base64`，响应头可读取 `content-type` 与 `content-disposition`。相对路径接在当前环境的基础地址后。同次脚本执行中的多个请求自动共享 CookieJar。请检查 `ok` 后再采用响应。 |
| `ctx.sign(field, message, *, algo="hmac-sha256", encoding="hex")` | 使用命名凭证签名。支持 `hmac-sha1`、`hmac-sha256`、`hmac-sha512`、`rsa-sha256`（PEM 私钥，PKCS#1 v1.5），以及将密钥拼在消息前后的 `md5-prefix`、`md5-suffix`、`sha256-prefix`、`sha256-suffix`。编码可选 `hex`、`HEX`、`base64`、`base64url`，两种 Base64 都保留标准填充。 |
| `ctx.cache_get(key)` / `ctx.cache_set(key, value, ttl=600)` / `ctx.cache_delete(key)` | 在同一宿主进程短期复用登录态。未命中返回 `None`，遇到 401 可删除后重新登录。条目按凭证槽和环境隔离，使用个人凭证的能力还按办理人隔离。有效期 10–3600 秒，单项 32 KiB，全局最多 512 项，按最近使用顺序淘汰。凭证轮换、删除或服务重启会清空对应缓存。 |
| `ctx.hmac_sha256(field, message)` | 在宿主端用命名凭证字段对消息签名，返回十六进制 HMAC-SHA256。 |
| `ctx.call_mcp(service, tool, arguments=None)` | 调用 `allowed_mcp_tools` 中列出的 `service.tool`，读取及对账阶段要求工具标为只读。 |
| `ctx.slot_data(slot, handler=None, receipt_id=None)` | 读取已授权前序槽的结构化数据。多份匹配时可按来源或已采纳回执编号指定。 |
| `ctx.slot_files(slot)` | 列出该槽可用的原件文件名。 |
| `ctx.read_slot_file(slot, filename, handler=None, receipt_id=None)` | 读取具体原件，返回 `filename`、`encoding` 和 `content`，文本为 UTF-8，二进制为 Base64。 |

## 查询与选源

普通对话和定时任务可用 `ListWorkTemplates(kind)` 查阅已发布模板的 `read_sources`，再按需调用 `QueryWorkSource(kind, step, scope, handler, proposal)`。外部 Agent 对应 `pulla_list_templates` 与 `pulla_query_source`。仅选定路线首步、无前序材料依赖的读取可以直接查询。沿用本账号权限、开单必填项、参数绑定和连接器凭证，返回本次证据、查询条件和取证时间。查询不创建成果流或交付记录。需要沿用某份原件的原始参数时，用复查快照。

发起、查看、刷新成果流和进入子单只展示当前状态。要向外部系统取证，可在步骤中点击查询，或由 Agent 调用读取能力。收到回执和采纳原件是两次独立操作。系统保留原文、传输状态与时间，业务含义由办理人或 Agent 核对。

`slot_data` 和 `slot_files` 的固定绑定仍从原件取值。同一能力对应多份已采纳回执时，参数表可给出 `参数名.receipt_id` 和可选编号。选源用于定位原件，不能修改锁定值，也不会把选源字段附加到对外请求。引用同名文件应使用原文件名，下载时添加的重名序号只用于区分文件。旧式无参数表的连接器按声明填写 JSON 对象。

## 原件与上传

返回 `_files` 可同时交付 PDF、工作簿、图片或文本。文件名须为纯文件名，每份解码后为 1 字节至 16 MiB，每次最多 20 份、合计 64 MiB。成果流引擎保存原始字节，证据中记录文件名、MIME、大小和 SHA-256。节点同时要求 JSON 回执时，系统会用这些摘要补齐回执文件。

```python
def capture(payload, ctx):
    response = ctx.http("GET", "/invoice", params={"id": payload["id"]}, raw=True)
    if not response["ok"]:
        raise ValueError("下载发票失败")
    return {"summary": "发票已下载", "_files": [{
        "filename": "invoice.pdf", "content_type": "application/pdf",
        "content_base64": response["content_base64"],
    }]}
```

声明式 HTTP 下载优先采用响应头中给出的文件名，其次采用节点声明。MCP 的嵌入资源（`blob` 或 `text`）和图片可以与结构化回执一起返回。

上传前序节点的文件时，先通过 `reads_slots` 或入参绑定声明来源，再调用 `ctx.http("POST", "/upload", files={"file": {"slot": "invoice", "filename": "invoice.pdf"}}, data={"account": "${cred.account}"})`。现算的文件可提供 `filename` 与 `content_base64` 或 `content_text`，可选 `content_type`。含文件的请求使用 multipart，`data` 可添加文本字段，正文上限为 64 MiB。请求预览显示表单字段名、文件名和字节数。

## 写入与对账

同步执行返回当次请求的原始回执。异步能力可配置按原请求号进行的只读回查。HTTP 配置测试及生产对账地址与只读查询方法，MCP 选择服务目录中标记为只读的工具，Python 提供 `reconcile(payload, ctx)`。异步回查保留变化的回执，内容相同的连续回包去重。HTTP 状态、返回体中的 `status`、`ok` 以及附件都交给办理者判断。请求发出后没有取得回执时保留待核对状态，避免重复写入。

## 导入与导出

下面是可直接导入的完整 v1 包。先替换示例域名，再把测试令牌填入加密凭证。导出携带接口契约、公共脚本及传输开关，凭证和试跑状态留在各自部署。

```json
{
  "format": "pulla-connector/v1",
  "connector": {
    "slug": "session-auth-demo",
    "name": "记录查询",
    "description": "使用当前测试系统的 API 令牌",
    "allowed_hosts": [
      "api.example.test"
    ],
    "base_url_test": "https://api.example.test/test",
    "base_url_prod": "https://api.example.test/prod",
    "allow_insecure_http": false,
    "skip_tls_verify": false,
    "credential_slot": "session-auth-demo",
    "credential_fields": [
      "token"
    ],
    "personal_credential_fields": [],
    "common_source": ""
  },
  "capabilities": [
    {
      "name": "record",
      "title": "读取记录",
      "kind": "capture",
      "driver": "http_declarative",
      "default_output_file": "record.json",
      "param_schema": [
        {
          "name": "record_id",
          "label": "编号",
          "type": "string",
          "required": true
        }
      ],
      "spec": {
        "method": "GET",
        "endpoint": "records/${record_id}",
        "headers": {
          "X-Token": "${cred.token}"
        },
        "timeout_seconds": 25
      }
    }
  ]
}
```

两个能力复用同一登录函数的完整示例见[两步登录示例包](../examples/connectors/session-auth-demo.connector.json)。更多包见[示例目录](../examples/connectors/README.md)。
