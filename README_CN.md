<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/pulla-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/pulla-lockup-light.svg" />
    <img src="docs/assets/brand/pulla-lockup-light.svg" alt="Pulla 普拉" width="236" />
  </picture>
</h1>

### 从 Workflow，进化到 Resultflow。<br/>我们必须假设，企业中的一切皆为混沌。

*源码开放（Source-Available）、可自部署的 Pull 式企业 AI 工作台 —— 把解题自由还给 Harness，把注意力拉回、能力封印、工单飞轮与技能飞轮交给系统。*

[![Release](https://img.shields.io/badge/release-v0.3.0-256c42?style=flat-square)](CHANGELOG.md)
[![License](https://img.shields.io/badge/license-Source--Available-2F5D42?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-1C1917?style=flat-square)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-Server%20%2B%20Apps-8a4b12?style=flat-square)](docs/MCP_SERVER.md)
[![CI](https://img.shields.io/badge/CI-checks-2F5D42?style=flat-square)](.github/workflows/ci.yml)

[English](README.md) · **简体中文**

[为什么是 Pulla](#为什么是-pulla) · [真实案例](#真实生产闭环企业内部-srm-的-10-步-resultflow) · [快速开始](#快速开始) · [核心机制](#四大核心机制) · [接入个人 Agent](#用你手头最顺手的-agentmcp) · [文档](#文档导航)

</div>

---

![Pulla 实机运行：左侧 Harness 自由解题，右侧工单逐盏亮绿灯](docs/assets/demo-green-lamps.gif)

*左侧保留 Harness 自由探索解题；右侧沿着 Resultflow 持续锚定「现在还需要什么？」——每份真实原件落盘后逐盏点亮绿灯，前置齐备后解封外部工具。*

---

## 为什么是 Pulla？

“Agent 比 Workflow 好”其实是个伪命题。模型越聪明，企业对流程确定性的需求反而越强——**只是执行 Workflow 的主体正在从人和死脚本变成 Agent**，编排重心必须从**约束过程（Action）**转向**锚定客观结果（Result）**。

> **Agent 时代企业化的第一性原理**：既然一切皆为混沌，能交给 Agent 的就全部交给 Agent——无论是在流程里画死分支，还是在代码里对可能返回的内容做判断、穷举 case 与对策，注定追不上现实。把判断还给智能，把边界留给系统。

![传统 Workflow vs Harness + 大 Skill vs Pulla 工单工作台](docs/assets/architecture-vs-workflow-3col-cn.png)

| 维度 | 传统 Workflow DAG（Push） | Harness + 大 Skill / 重型状态机 | Pulla Resultflow（Pull） |
| :--- | :--- | :--- | :--- |
| **预先设计什么** | 分支、循环与异常补丁 | 万字 SOP Prompt，或层层 Hook/HITL | 业务意图、必交原件与外部能力边界 |
| **谁来解题** | 编排者提前写死路径 | 靠模型“不失忆”，或沦为“是否继续”机器 | 人与 Harness 自由探索，系统不设限 |
| **长任务偏移时** | 一遇例外即崩 | 压缩后规则易丢，开放工具易误调 | 引擎持续报出缺失原件，强制拉回注意力 |
| **最后留下什么** | 日志与碎片聊天 | 难以复核的对话记录 | 可复用的原件台账、外部回执与技能资产 |

---

## 真实生产闭环：企业内部 SRM 的 10 步 Resultflow

接入企业内部真实 SRM 系统的一次端到端运行——**Harness 全程自主解题（查重、匹配模板、核对回读），同时沿着 10 步 Resultflow 稳稳交付并真实落库**（已移除环境边栏并对后台敏感信息做脱敏）：

> 7 项 SRM MCP 能力发布前测通 → Harness 自主推进 10 / 10 步（每步以真实原件收口、仅用 24% 上下文）→ 7 份原件自动归档 → 外部 SRM 后台实证落库

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/01_preflight_all_green.png" alt="发布预检全绿" /><br/>
      <sub><b>① 发布预检全绿</b> · 7 项真实 SRM MCP 能力全测通，测试/生产双凭证槽就绪</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/02_order_running_4of10.png" alt="10步工单推进至第4步" /><br/>
      <sub><b>② 长工单自主推进（4/10）</b> · 前 4 步亮绿灯，第 5 步停在琥珀灯等待人工确认写回，上下文仅 6.7%</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/03_order_archived_10of10.png" alt="10/10全绿归档" /><br/>
      <sub><b>③ 10/10 全部落盘归档</b> · 7 份真实原件收口、主数据全部写入核对一致</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/04_srm_backend_verified.png" alt="外部SRM后台实证落库" /><br/>
      <sub><b>④ 外部 SRM 后台回验</b> · 真实数据已落库（已移除地址栏并对背景敏感信息脱敏）</sub>
    </td>
  </tr>
</table>

<details>
<summary><b>查看模板演进 v2 截图</b>（人工删节点后，设计台 Agent 自动体检并清理 6 处残留引用）</summary>

![模板迭代 v2 自动清理残留引用](docs/assets/cases/srm/05_template_v2_cleanup.png)

</details>

---

## 快速开始

### 一行本地安装（免 Docker）

支持 **macOS 11+、Linux（glibc x86_64 / arm64）、Windows 10/11 x64**：

```sh
# macOS / Linux（国内镜像加速）
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh
pulla start
```

```powershell
# Windows（原生 PowerShell）
irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
```

启动后访问 **`http://localhost:8780`** 创建首个管理员账号，填好模型 API Key 即可开单体验。本地模式与 Docker 模式均支持账号级隔离（详见[容器与安全](docs/CONTAINER_AND_SECURITY.md)）。

### 团队生产部署（Docker）

编排 Pulla 主服务 + PostgreSQL 16 + 轻量 `:slim` 沙箱容器（如需容器内浏览器，附加 `--with-browser`）：

```sh
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh -s -- --docker
```

<details>
<summary><strong>常用 CLI 命令、浏览器运行时说明与源码启动</strong></summary>

```sh
pulla start            # 后台启动（http://localhost:8780；加 --no-browser 可跳过浏览器准备）
pulla status           # 查看运行模式、PID 与健康状态
pulla logs -f          # 实时查看日志
pulla stop             # 停止服务
pulla doctor           # 环境、浏览器与隔离自检
pulla setup-browser    # 修复或重装浏览器运行时（--force）
pulla upgrade          # 一键升级到最新版本
```

- 首次 `pulla start` 会按需准备本地浏览器环境（已有 Chrome/Edge 约 40–90 秒；否则下载精简 Chromium 约 2–4 分钟，后续启动毫秒级跳过）。
- 隔离实现：macOS `sandbox-exec`、Linux `bubblewrap`、Windows `AppContainer` + Job Objects；Docker 模式为每个账号提供独立容器。
- **源码启动（零配置 SQLite）**：
  ```sh
  uv sync --extra server --extra harness --extra dev
  npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
  uv run --no-sync pulla start -f
  ```

详见 [docs/QUICKSTART.md](docs/QUICKSTART.md)。

</details>

---

## 四大核心机制

**过程自由，结果锚定。**

- **注意力拉回** — 工单状态与缺口活在对话之外的独立引擎里。即便经历多轮噪音或上下文压缩，引擎也会通过精简焦点视图与结构化拒绝（缺件或文件名不符直接报错）把 Harness 注意力拉回客观缺口。
- **能力封印** — 企业连接器（`HTTP` / `MCP` / `Python`）与日常对话 MCP 池物理隔离。高风险外部工具默认封存在后端，前置原件齐备前 Agent 不可见、不可调；解封后预览参数、经确认由工单引擎代理执行并留存原始回执。
- **工单飞轮** — 完结工单的真实原件自动归档进企业台账（带 SHA-256 摘要，跨部门按模板权限隔离），成为下一次任务的有力依据；同时只如实记录重做/跳过/拒绝等真实摩擦数据，持续驱动模板演化。
- **技能飞轮** — 把流程约束从 `SKILL.md` 剥离交给工单后，企业技能池终于回归纯粹的专业手艺；个人在办理中沉淀的有效修订可直接提审回流企业技能池，让团队手艺随真实任务越跑越厚。

---

## 用你手头最顺手的 Agent（MCP）

Pulla 内置标准 **MCP Server + 4 个 MCP Apps**，不强迫团队更换原有工具：

- **直连 Cursor、Claude Code、Codex、Antigravity** —— 在「我的设置 → 外部接入（MCP）」一键生成个人配置。
- **对话内原地弹出确认卡** —— 支持 MCP Apps 的宿主直接渲染进度与确认卡；纯文本终端自动附带同一张工单的网页直链。
- **内置 Resultflow 技能包** —— 可一键安装 `pulla://skill/SKILL.md`，让外部 Agent 原生按 Pull 方式建单办单。
- **按办理人身份调用** —— 使用加密企业凭证槽或个人凭证，不泄露共享管理员密钥。

👉 [个人 Agent（MCP）接入指南](docs/MCP_SERVER.md)

---

## 适用边界

- **最适合**：过程高发散、但最终产出物可预先命名的复杂企业工作（如供应商建档、月末结账对账、跨系统主数据核对、发布归档等）。
- **不强套**：法理上要求固定岗位按固定顺序签字的刚性 OA 审批流，以及连阶段产出都无法命名的纯开放式创意探索。

完整产品哲学（含纯产出物与事实凭证区分、上游变更与例外处理等）见 [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md)。

---

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [产品哲学](docs/PHILOSOPHY.md) | 从 Workflow 到 Resultflow、假设一切皆混沌、适用边界 |
| [后 Workflow 时代（长文）](docs/POST_WORKFLOW.md) | 为什么现有三条路都卡壳，以及高频问题 Q&A |
| [快速开始与运维](docs/QUICKSTART.md) | 部署、升级、备份与健康探针 |
| [个人 Agent 接入（MCP）](docs/MCP_SERVER.md) | Cursor / Claude Code / Codex / Antigravity 与 MCP Apps 卡片 |
| [企业连接器开发](docs/CONNECTORS.md) | 域名白名单、加密凭证槽与 `.connector.json` 规范 |
| [账号与权限](docs/ACCOUNTS_AND_PERMISSIONS.md) | 5 类多选模块管理员、扁平分组与跨部门归档严格隔离 |
| [容器与安全](docs/CONTAINER_AND_SECURITY.md) | 本地与 Docker 账号隔离、Socket 代理与运行限制 |
| [系统架构](docs/ARCHITECTURE.md) | SQLite / PostgreSQL 双后端、Harness 边界与可复现脚本 |
| [版本更新记录](CHANGELOG.md) | 各版本变更记录 |

### 参与贡献

最容易上手的贡献方式是在 [`examples/connectors/`](examples/connectors/README.md) 提交零密钥的企业连接器包（`*.connector.json`），详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 许可证与上游声明

Pulla 采用 **Source-Available（非 OSI 开源协议）** 形式在 [Pulla 社区许可证 v1.0](LICENSE) 下发布（基于 Apache 2.0，附多租户商业托管/转售限制条款）；企业内部自部署与商用均免费。

- **上游 SDK 与预构建镜像再分发说明**：Pulla 的沙箱执行层与预构建 `pulla-runner` Docker 镜像内嵌了 `claude-agent-sdk` 及对应版本的 Linux Claude Code CLI 二进制文件。该部分组件的使用与再分发受 Anthropic 上游 SDK 许可及 [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms) 约束；自部署或二次分发镜像的团队需自行确认并遵守 Anthropic 相关条款。
- **第三方组件**：完整第三方依赖署名与许可清单见 [第三方组件声明](THIRD_PARTY_NOTICES.md)。
