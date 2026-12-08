# 企业连接器

在 **企业管理 → 企业连接器** 建立系统并声明测试与生产地址。系统下的每项能力约定业务输入和一份交付文件。模板设计者可以把验证过的能力绑定到工单步骤，办理人按模板提交材料或确认写入。

## 接入与试跑

- 有 MCP 地址时，打开「管理连接器 MCP 源」，选择 Streamable HTTP、SSE 或 stdio，连接并同步工具。选中一个工具即可预填名称、读写类型和业务参数。专用源保存在独立的连接器目录，原有登记会随升级自动迁移。日常对话仍从企业 MCP 池订阅服务。HTTP 源支持固定业务请求头，可选择系统并用 `auth_schema` 将凭证字段映射到请求头，例如 `[{"key":"token","header":"X-Token"}]`。需要 Bearer 时可以只声明 `{"key":"token"}`。stdio 在隔离的 Docker 进程中运行，需要可用的运行镜像。
- 有 cURL、旧脚本或接口文档时，可以在「助手协助接入」中上传材料，或直接在能力编辑器中编写。Agent 可创建系统、声明凭证字段、封装能力及试跑。管理员在对话的加密录入卡中保存密钥。测试与生产分别填写。已粘贴到对话的测试密钥建议轮换。
- 只有后台账号时，开启「云电脑探路」和「内置浏览器」，由本人处理账号登录与二次验证。随后可让助手参考已授权业务页面的接口结构编写能力。
- 在「试跑」填写样例业务输入。调试面板给出请求实际访问的 URL、方法、状态码、耗时、脚本输出和错误位置。写能力会真实调用测试系统。更改公共脚本后，引用该系统的能力需要重新验证。

接入会话按管理员单独保存，可从接入工作台切换。具有连接器管理权限的模板设计者也可在设计台中就地创建、试跑，再将能力绑定到当前草稿的指定步骤。普通模板设计者可以选用已开放的能力。

## 能力、参数与凭证

`capture` 读取数据，`action` 提交写入。支持 `http_declarative`、`mcp_sealed` 和 `python_isolated`。通过 `param_schema` 定义输入类型和必填项，在模板中绑定固定值、开单资料、前序文件或办理时输入。HTTP URL、请求头和 JSON 正文支持 `${order_no}` 等业务引用。`${cred.token}` 引用系统声明的某个共享或个人凭证字段，实际请求时由执行端注入。声明式能力和 Python 代理共用主机白名单。

共享字段列在 `credential_fields`；个人字段列在 `personal_credential_fields`，由本人在「我的设置 → 系统凭证」填写。两组字段需使用不同名称。试跑使用当前管理员的测试凭证，正式办理使用工单所有者的生产凭证。管理工具只返回配置状态。源码、公共脚本和导出包中使用字段引用。

连接器默认仅连接证书有效的 HTTPS 主机。内网 HTTP、自签名 TLS 各有独立的系统开关，只对该系统白名单内的主机生效。请直接配置最终 URL，重定向会终止请求。`spec.timeout_seconds` 默认 25 秒，可以设置为 5 至 120 之间的整数。HTTP 和隔离脚本支持最大 5 MiB 的业务回执。

## Python 接口

脚本读取业务参数用 `payload["order_no"]`。入口为 `def capture(payload, ctx)` 或 `def execute(payload, ctx)`。系统公共脚本 `common_source` 内的函数通过 `from common import login` 等语句引用。可正常使用 Python 标准库（如 `json`、`base64`、`hashlib`、`re`、`time`、`uuid`、`xml`、`urllib.parse` 等），子进程在清空宿主环境变量的隔离进程中运行，凭据仅留在宿主 RPC 桥中不进入子进程。使用 `print()` 查看试跑日志，日志上限 32 KiB。

| 方法 | 行为 |
| --- | --- |
| `ctx.http(method, url, *, headers=None, params=None, json=None, body=None, use_credentials=True)` | 返回 `status`、`ok`、`data`（解析所得 JSON）和 `text`。相对路径接在当前环境的基础地址后。同次脚本执行中的多个请求自动共享 CookieJar。请检查 `ok` 后再采用响应。 |
| `ctx.hmac_sha256(field, message)` | 在宿主端用命名凭证字段对消息签名，返回十六进制 HMAC-SHA256。 |
| `ctx.call_mcp(service, tool, arguments=None)` | 调用 `allowed_mcp_tools` 中列出的 `service.tool`，读取及对账阶段要求工具标为只读。 |
| `ctx.slot_data(slot)` | 读取已授权前序槽的结构化数据。 |
| `ctx.slot_files(slot)` | 列出该槽可用的原件文件名。 |
| `ctx.read_slot_file(slot, filename)` | 读取具体原件，返回 `filename`、`encoding` 和 `content`，文本为 UTF-8，二进制为 Base64。 |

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
