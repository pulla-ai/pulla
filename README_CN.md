<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/pulla-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/pulla-lockup-light.svg" />
    <img src="docs/assets/brand/pulla-lockup-light.svg" alt="Pulla 普拉" width="236" />
  </picture>
</h1>

### 企业需要 AI，但企业不再需要“聪明人”去预先定义 Workflow。

*源码开放（Source-Available）、可自部署的 Pull 式企业 AI 工作台 —— 真实交付原件、密封企业连接器、人工确认边界，与个人 Agent（MCP）原生互通。*

[![许可证](https://img.shields.io/badge/license-Pulla%20Community%20(Source--Available)-2F5D42?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-1C1917?style=flat-square)](pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-Compose-1C1917?style=flat-square)](docker-compose.yml)
[![MCP](https://img.shields.io/badge/MCP-Server%20%2B%20Apps-2F5D42?style=flat-square)](docs/MCP_SERVER.md)
[![CI](https://img.shields.io/badge/CI-checks-2F5D42?style=flat-square)](.github/workflows/ci.yml)

[English](README.md) · **简体中文**

[三分钟部署](#三分钟一键部署) · [为什么是 Pulla](#为什么不是又一个-workflow-编排器) · [30 秒看懂流转](#30-秒看懂一张工单如何流转) · [个人 Agent 接入](#用你手头最爱的-agent或用自带工作台) · [界面一览](#界面一览) · [文档导航](#文档导航)

</div>

---

![传统 Workflow 与 Pulla 工单架构对比](docs/assets/architecture-vs-workflow.png)

![Pulla 核心流程演示](docs/assets/demo.gif)

## 三分钟一键部署

### 一行免 Docker 安装（个人与轻量小团队推荐）

通过 `uv` 自动安装独立 Python 运行环境、预构建前端、`pulla` CLI、内置浏览器能力与完整连接器，支持 **macOS 11+（Apple Silicon / Intel）、Linux（glibc x86_64 / arm64）、Windows 10/11 x64**。

> 首次 `pulla start` 会自动准备本地浏览器环境（本机已有 Chrome/Edge 时增加约 40–90 秒 / 80–120 MB 磁盘；无系统浏览器时自动下载 Chromium 约 2–4 分钟 / 350–450 MB 磁盘，已启用 `--no-shell` 省去冗余 headless shell；后续启动毫秒级跳过）。不需要浏览器工具可加 `--no-browser`。
> 普通模式新装和 `pulla upgrade` 后，Pulla 启动时都会自动检查账号隔离。macOS 使用系统的 sandbox-exec。Linux 优先使用系统的 bubblewrap，缺少时使用随依赖安装的版本，需要 Bash 和可用的用户命名空间。Windows 使用 AppContainer 和作业对象，免 Docker、免 WSL。已有 Git Bash 会直接复用，缺少时自动在后台下载并校验便携版。隔离未就绪时仍可查看工单和台账，本地执行暂停，可用 `pulla doctor` 查看原因。

```sh
# macOS / Linux：
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh
# 国内镜像加速：
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh
```

Windows PowerShell

```powershell
irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
```

日常管理命令：

```sh
pulla start            # 后台启动（http://localhost:8780；加 --no-browser 可跳过浏览器）
pulla status           # 查看运行模式、PID 与健康状态
pulla logs -f          # 实时查看日志
pulla stop             # 停止服务
pulla doctor           # 环境与依赖自检（含 SDK CLI、浏览器与 python_isolated 状态）
pulla setup-browser    # 修复或强制重装本地浏览器环境（--force）
pulla upgrade          # 一键升级到最新版本
```

> **账号文件隔离**同时适用于本地和 Docker 模式。会话有各自的默认工作目录，同一账号可以直接复用其他会话的文件。删除会话会保留文件。全自动模式免权限弹窗，账号边界仍然生效。详见[运行要求与限制](docs/CONTAINER_AND_SECURITY.md)。

### 首次打开（3 分钟上手）

1. 浏览器打开 **`http://localhost:8780`**，直接在登录页创建首个管理员账号。
2. 在「企业设置 → 模型」或「我的设置」中填好模型 API Key 并点击测试连通。
3. 立即开始对话、设计你的第一张企业工单模板、接入真实业务连接器，或通过 MCP 接入你的 Cursor / Claude Code / Codex。

### 团队 / 生产 Docker 模式

自动编排 **Pulla 主服务 + PostgreSQL 16 + 轻量 `:slim` 沙箱镜像**（如需内置容器浏览器，附加 `--with-browser`）：

```sh
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh -s -- --docker
# 国内高速镜像（阿里云 ACR 加速）：
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh -s -- --docker
# 附带容器内置浏览器：
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh -s -- --docker --with-browser
```

<details>
<summary><strong>标准 Docker Compose 或本地源码开发启动</strong></summary>

**标准 Docker Compose（从克隆仓库启动）：**
```sh
git clone https://github.com/pulla-ai/pulla.git && cd pulla
# 推荐：自动生成随机密钥与可写 ./pulla/data 目录
sh install.sh --docker
# 若手动配置：复制 .env.example 为 .env，填入可写绝对路径 PULLA_HOST_DATA_DIR=$PWD/data
# 以及 PULLA_SECRET_KEY / POSTGRES_PASSWORD（各执行 openssl rand -hex 32），再运行：
docker compose up -d
```

**本地源码开发（默认零配置 SQLite + 本地免 Docker 模式）：**
```sh
uv sync --extra server --extra harness --extra dev
npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
uv run --no-sync pulla start -f
```

升级、PostgreSQL 备份、公开部署安全加固与故障排查详见 [docs/QUICKSTART.md](docs/QUICKSTART.md) 与 [docs/CONTAINER_AND_SECURITY.md](docs/CONTAINER_AND_SECURITY.md)。

</details>

---

## 为什么不是又一个 Workflow 编排器？

**Workflow 约束的是「应该怎样去 Action」；Pulla 只约束「Result 的客观存在性」。** 模型负责自主解题，系统负责落实企业需要的东西。

在真实的混沌业务里提前画死上百条分支和异常规则，规则本身只会制造更大的混沌，把 AI 的聪明劲消耗在背诵脆弱 SOP 上。**Pulla 把企业 AI 从 Push 硬推反转为 Pull 拉动**，一张工单只立住三条客观边界：

1. **业务意图** —— 这张工单要解决什么问题、交付到哪个终点。
2. **真实文件原件** —— 每个坍缩点必须留下哪些打得开的真实文件（区分 Agent 产出的纯产出物与引擎代执签发的系统凭证）。
3. **确认边界** —— 外部写入默认逐次预览和确认。企业允许时，办理人可为当前会话单独授权全自动执行。已落地的写入受到保护，上游修改不会静默撤销外部结果。

边界以内的全部探索过程，彻底交还给办理人与 Agent 自由发挥。Pulla 不替人做业务裁判——**系统保证「该有的东西在场」，人保证「在场的东西可信」**（详见 [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md) 中的完整产品哲学与适用边界）。

| | 传统 Workflow DAG | Pulla Pull 工单 |
| :--- | :--- | :--- |
| **预先设计什么** | 节点调用顺序、分支判断与脆弱参数胶水 | 业务意图、必交文件槽与人工确认边界 |
| **过程由谁解题** | 编排者提前写死执行路径 | 办理人与 Agent 在隔离环境里自由探索 |
| **上游依据变化时** | 开发者手写复杂的重跑与回滚策略 | 修改上游原件，受影响的下游步骤自动重置 |
| **最后留下什么** | 零散聊天记录或技术日志 | 可查阅的修订版工单、原件（SHA-256）与系统回执 |

---

## 30 秒看懂一张工单如何流转

无论是 50 步月末结账、采购付款核对，还是版本发布材料交付：

1. **按意图开单** —— 在工作台选用已发布模板，或由个人 Agent 识别业务意图后主动询问开单；开单范围与必交文件一目了然。
2. **自由解题，交付原件** —— 在会话内查资料、写脚本、用内置浏览器，按约定提交文件。Docker 模式为每个账号提供独立容器，本机模式通过系统沙箱隔离账号文件。
3. **保留修改历史** —— 修订上游材料会重置受影响的后续步骤。已有不可逆写入时，先核实外部状态并按系统提示处理。
4. **核对写入，归档交接** —— 默认在变更预览上确认后派发。归档会标明提前结束、跳过、自述替代及未决回执。有权查阅的人可查看原件和来源会话的完整用户与助手正文，详见[账号与权限](docs/ACCOUNTS_AND_PERMISSIONS.md)。

---

## 用你手头最爱的 Agent，或用自带工作台

不必强迫工程师和业务骨干放弃自己趁手的 AI 工具。Pulla 在自带完整企业工作台之外，原生提供 **MCP Server + MCP Apps** 能力：

- **直连 Cursor、Claude Code、Codex、Antigravity** —— 在「我的设置 → 外部接入（MCP）」一键生成个人配置，粘贴即可把个人 Agent 接入企业工单体系。
- **对话内原地弹出确认卡** —— 支持 MCP Apps 的宿主直接在对话里展示工单进度与外部写入确认卡；纯文本终端也会获得同一张工单的网页直链。
- **内置哲学技能包** —— 支持本地 Skills 的客户端可一键安装 `pulla://skill/SKILL.md`，让外部 Agent 天然遵循“事实坍缩”方式建单与办单，不把工单画成传统流程图。
- **按办理人身份调用系统** —— 外部连接器支持企业加密凭证槽或办理人本人的系统凭证，权责清晰，绝不泄露共享管理员密钥。

👉 [个人 Agent（MCP）接入指南](docs/MCP_SERVER.md)

---

## 为真实企业落地的核心底座

- **文件交付** —— 工单保留交付文件、内容摘要和修订历史。人工或助手自行提交的外部说明标注为自述替代。无原件的子单会生成摘要，摘要不计入交付原件。
- **企业连接器（与日常 MCP 池物理隔离）** —— 按业务系统统一管理主机白名单、测试/生产双环境加密凭证与强类型入参（支持 `HTTP`、`MCP`、`Python`），并支持零密钥 `.connector.json` 导出复用；日常对话 MCP 池与工单写入连接器严格分离。
- **不可逆动作** —— 默认由本人确认。会话授权的自动派发会单独标注。回执未知时按原请求号只读核对，移出步骤后仍可追查。防止重复落账还需要外部系统正确处理幂等键。
- **轻量企业治理与跨部门隔离** —— 5 类可多选组合的模块管理员（总管理 / 工单模板 / 连接器 / 技能池 / MCP 池）、扁平成员分组、模板标签筛选，以及**严格的跨部门归档隔离**（无权看到的模板，连同事在该模板下的归档与原件也彻底不可见）。
- **单账号隔离容器与中英一键切换** —— 每位成员拥有独立 Docker 沙箱（`/pulla/*` 虚拟工作区 + 独立 Chromium 浏览器配置），界面支持左上角一键切换 **简体中文 / English**。

> **平价模型就能稳跑长流程，不绑定昂贵旗舰模型。**
> 推荐直接从 `deepseek-v4.1-flash` 等高性价比模型起步（单供应商卡片支持挂载多模型）。在一项可复现的本地实测中，`deepseek-v4.1-flash` 经 50 次串行请求生成并逐份核对（来源编号 + 期末结余）了 **50 份对账交付原件，全程仅用时 97.6 秒**，工单引擎 100% 验收通过。[复现实测脚本 →](scripts/check-long-order.py)

## 界面一览

**工单交付原件、人工确认与真实外部回执**
![工单办理与文件交付界面](docs/assets/work-order.png)

**企业连接器 —— 允许域名白名单、加密凭证槽与强类型能力**
![企业连接器与外部写入确认界面](docs/assets/connector-review.png)

**工单模板设计台 —— 极简 Pull 步骤、真实交付文件与人工确认边界**
![工单模板设计台与企业归档视图](docs/assets/file-manager.png)

---

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [产品哲学](docs/PHILOSOPHY.md) | 为什么 Pull 优于传统 Workflow、文件铁律与责任归人 |
| [部署、升级与备份](docs/QUICKSTART.md) | Docker Compose 一键部署、源码启动、数据备份与健康探针 |
| [个人 Agent 接入（MCP）](docs/MCP_SERVER.md) | Cursor / Claude Code / Codex / Antigravity 接入与 MCP Apps 确认卡 |
| [企业连接器开发](docs/CONNECTORS.md) | 凭据密封、两层自定义入参与 `.connector.json` 社区包规范 |
| [账号与权限](docs/ACCOUNTS_AND_PERMISSIONS.md) | 5 类多选模块管理员、扁平分组与跨部门归档严格隔离 |
| [容器与安全](docs/CONTAINER_AND_SECURITY.md) | 单账号隔离容器、`/pulla/*` 虚拟路径、Socket 代理隔离与 TTL 基线 |
| [系统架构](docs/ARCHITECTURE.md) | SQLite / PostgreSQL 双后端、Harness 边界与扩展架构 |
| [版本更新记录](CHANGELOG.md) | 各版本功能变更与升级要点 |

### 参与贡献

最容易上手的贡献方式是在 [`examples/connectors/`](examples/connectors/README.md) 下提交零密钥的 **企业连接器包（`*.connector.json`）**。详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 许可证与上游声明

Pulla 采用 **Source-Available（非 OSI 开源协议）** 形式在 [Pulla 社区许可证 v1.0](LICENSE) 下发布（基于 Apache 2.0，附多租户商业托管/转售限制条款）；企业内部自部署与商用均免费。

- **上游 SDK 与预构建镜像再分发说明**：Pulla 的沙箱执行层与预构建 `pulla-runner` Docker 镜像内嵌了 `claude-agent-sdk` 及对应版本的 Linux Claude Code CLI 二进制文件。该部分组件的使用与再分发受 Anthropic 上游 SDK 许可及 [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms) 约束；自部署或二次分发镜像的团队需自行确认并遵守 Anthropic 相关条款。
- **第三方组件**：完整第三方依赖署名与许可清单见 [第三方组件声明](THIRD_PARTY_NOTICES.md)。
