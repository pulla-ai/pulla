<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/pulla-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/pulla-lockup-light.svg" />
    <img src="docs/assets/brand/pulla-lockup-light.svg" alt="Pulla 普拉" width="236" />
  </picture>
</h1>

### 从 Workflow，进化到 Resultflow（成果流）。<br/>我们必须假设，企业中的一切皆为混沌。

*源码开放（Source-Available）、可自部署的 Pull 式企业 AI 工作台 —— 建一个成果流，让 Pulla 执行：把解题自由还给 Harness，把注意力拉回、能力封印、成果流飞轮与技能飞轮交给系统。*

[![Release](https://img.shields.io/github/v/release/pulla-ai/pulla?style=flat-square&color=256c42)](https://github.com/pulla-ai/pulla/releases)
[![License](https://img.shields.io/badge/license-Source--Available-2F5D42?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-1C1917?style=flat-square)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-Server%20%2B%20Apps-8a4b12?style=flat-square)](docs/MCP_SERVER.md)
[![CI](https://img.shields.io/badge/CI-checks-2F5D42?style=flat-square)](.github/workflows/ci.yml)

[English](README.md) · **简体中文**

[为什么是 Pulla](#为什么是-pulla) · [端到端示例](#端到端示例供应商准入与上线的-10-步-resultflow) · [快速开始](#快速开始) · [核心机制](#四大核心机制) · [接入个人 Agent](#用你手头最顺手的-agentmcp) · [文档](#文档导航)

</div>

---

![Pulla 实机运行：左侧 Harness 自由解题，右侧成果流逐盏亮绿灯](docs/assets/demo-green-lamps.gif)

*左侧保留 Harness 自由探索解题；右侧沿着成果流（Resultflow）持续锚定「现在还需要什么？」——每份真实原件落盘后逐盏点亮绿灯，前置齐备后解封外部工具。*

---

## 为什么是 Pulla？

横轴是企业必须扛的**责任**（可控 · 可沉淀 · 飞轮），纵轴是 Agent 释放的**效率**（自主解题）。四条路线落在同一张第一象限里——`Workflow` 局势危险但企业离不开，`开放 Harness` 个人很爽但落不下地，`强约束 Harness` 硬焊死两头不讨好，只有右上角的 **Resultflow（成果流）** 同时站住高效率与高责任。

![第一象限：责任 × 效率（Workflow、开放 Harness、强约束 Harness 与 Pulla Resultflow 的位置）](docs/assets/quadrant-responsibility-efficiency-cn.png)

> **Agent 时代企业化的第一性原理**：既然一切皆为混沌，能交给 Agent 的就全部交给 Agent——在流程或代码里穷举 case 注定追不上现实。把解题自由还给智能，把**可控、可沉淀与飞轮**交给系统。

![传统 Workflow vs Harness + 大 Skill vs Pulla 成果流工作台](docs/assets/architecture-vs-workflow-3col-cn.png)

| 维度 | 传统 Workflow DAG（Push） | Harness + 大 Skill / 重型状态机 | Pulla 成果流 / Resultflow（Pull） |
| :--- | :--- | :--- | :--- |
| **预先设计什么** | 分支、循环与异常补丁 | 万字 SOP Prompt，或层层 Hook/HITL | 业务意图、必交原件与外部能力边界 |
| **谁来解题** | 编排者提前写死路径 | 靠模型“不失忆”，或沦为“是否继续”机器 | 人与 Harness 自由探索，系统不设限 |
| **长任务偏移时** | 一遇例外即崩 | 压缩后规则易丢，开放工具易误调 | 引擎持续报出缺失原件，强制拉回注意力 |
| **最后留下什么** | 日志与碎片聊天 | 难以复核的对话记录 | 可复用的原件台账、外部回执与技能资产 |

---

## 端到端示例：供应商准入与上线的 10 步 Resultflow

接入采购主数据 / SRM 系统的一次 10 步端到端运行——**Harness 全程自主解题（查重、建档、分级匹配、回读核验），沿着成果流逐盏亮绿灯并沉淀真实原件与系统回执**：

> 发布检查全绿 → Harness 自主推进 10 / 10 步（每步真实原件收口，外部写入经本人确认）→ 11 份原件自动归档并如实暴露缺口 → 采购主数据后台实证落库

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/01_preflight_all_green.png" alt="发布检查全绿" /><br/>
      <sub><b>① 发布检查全绿</b> · 结构、能力绑定与试跑校验全部通过，发布生成不可变版本</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/02_order_running_4of10.png" alt="10步成果流推进至第4步" /><br/>
      <sub><b>② 长任务成果流自主推进（4/10）</b> · 前 4 步亮绿灯，对话以轻量事件条与业务动作推进</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/03_order_archived_10of10.png" alt="10/10全绿归档" /><br/>
      <sub><b>③ 10/10 全部落盘归档</b> · 11 份原件自动留档、主数据回读核验一致，待核事项如实披露</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/04_srm_backend_verified.png" alt="采购主数据后台实证落库" /><br/>
      <sub><b>④ 采购主数据后台实证落库</b> · 本地模拟演示后台已写入新供应商 <code>SUP1001</code> 并更新为已上线</sub>
    </td>
  </tr>
</table>

<details>
<summary><b>展开查看更多界面一览</b>（外部写入确认卡、回执核对、台账归档、宽表搜索、连接器与我的文件）</summary>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/action-confirm-preview.png" alt="外部写入确认卡" /><br/>
      <sub><b>外部写入预览与本人确认</b> · 中文业务参数与变更摘要摆到眼前，确认后引擎代理执行</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/receipt-review.png" alt="外部回执待核对" /><br/>
      <sub><b>回执待核对与防重写入</b> · 轻量系统事件条 + 业务回执号核对，收起高风险重发入口</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/archived-originals.png" alt="办结归档与留档原件" /><br/>
      <sub><b>办结归档与留档原件</b> · 原件置顶展示，所有底层审计证据与原始回执收进抽屉按需展开</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/ledger-archive-detail.png" alt="企业台账归档详情" /><br/>
      <sub><b>企业台账结论与依据</b> · 跨岗位同事按模板权限核对结论、原件与系统审计回执</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/history-revisions.png" alt="办理历史与只读快照" /><br/>
      <sub><b>办理历史与只读快照</b> · 自动折叠内部状态步进，任意修订号均可切回只读快照复核</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/spreadsheet-search.png" alt="Excel 宽表原表行号与全表搜索" /><br/>
      <sub><b>宽表原表行号与全表搜索</b> · 搜索翻页始终保留第 1 行表头、标注原表行号并高亮命中词</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/work-order.png" alt="成果流中心" /><br/>
      <sub><b>成果流中心</b> · 按标签与板块检索企业模板，清晰标注系统读写、人工确认与交付原件节点</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/05_template_v2_cleanup.png" alt="成果流模板管理" /><br/>
      <sub><b>成果流模板管理</b> · 统一管理版本状态、可见范围、起草下一版与可视化设计台</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/connector-review.png" alt="企业连接器复核" /><br/>
      <sub><b>企业连接器</b> · 与日常对话物理隔离，默认呈现业务读写属性与测通状态，协议细节按需展开</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/file-manager.png" alt="我的文件与原件预览" /><br/>
      <sub><b>我的文件与原件预览</b> · 按会话查看真实落盘的交付原件，支持 Markdown / 表格在线预览</sub>
    </td>
  </tr>
</table>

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

启动后访问 **`http://localhost:8780`** 创建首个管理员账号，填好模型 API Key 即可启动第一条成果流体验。本地模式与 Docker 模式均支持账号级隔离（详见[容器与安全](docs/CONTAINER_AND_SECURITY.md)）。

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
- 本机模式下，macOS 使用 `sandbox-exec`，Linux 使用 `bubblewrap`。Windows 命令使用 AppContainer，浏览器使用按账号限制的进程令牌，进程树由 Job Object 统一回收。Docker 模式为每个账号提供独立容器。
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

- **注意力拉回** — 成果流状态与缺口活在对话之外的独立引擎里。即便经历多轮噪音或上下文压缩，引擎也会通过精简焦点视图与结构化拒绝（缺件或文件名不符直接报错）把 Harness 注意力拉回客观缺口。
- **能力封印** — 企业连接器（`HTTP` / `MCP` / `Python`）与日常对话 MCP 池物理隔离。高风险外部工具默认封存在后端，前置原件齐备前 Agent 不可见、不可调；解封后预览参数、经确认由成果流引擎代理执行并留存原始回执。
- **成果流飞轮** — 完结成果流的真实原件自动归档进企业台账（带 SHA-256 摘要，跨部门按模板权限隔离），成为下一次任务的有力依据；同时只如实记录重做/跳过/拒绝等真实摩擦数据，持续驱动模板演化。
- **技能飞轮** — 把流程约束从 `SKILL.md` 剥离交给成果流后，企业技能池终于回归纯粹的专业手艺；个人在执行中沉淀的有效修订可直接提审回流企业技能池，让团队手艺随真实任务越跑越厚。

<details>
<summary><b>展开查看四大机制的工程细节</b></summary>

- **注意力拉回**
  - **独立状态之外的真相**：缺哪份原件、叫什么名字与后缀，都以引擎侧记录为准，不指望模型靠记忆复述 SOP。
  - **结构化拒绝**：交错文件、漏交原件或只做口头汇报，都会直接返回明确报错原因，强制把注意力拉回正轨。
  - **低噪音焦点视图**：每轮仅同步当前缺口与必要上下文，避免把长历史和整本规则重新塞爆窗口。
- **能力封印**
  - **物理池隔离**：日常探索工具与企业高风险写入能力完全分离，避免开放工具池下注意力涣散后的误调。
  - **按前置原件解封**：齐备前工具根本不暴露给模型；解封后先展示实际调用参数预览，再由引擎代理发出。
  - **隔离凭证 + 原始回执**：按办理人加密凭证槽隔离，测试/生产双槽切换，每次外部调用原样归档回执。
- **成果流飞轮**
  - **真原件入账**：每条成果流结束后产出物带 SHA-256 摘要自动归档，按模板权限控制跨部门可见范围，而非散落在聊天记录里。
  - **一键喂给下一轮**：历史归档的成果原件可直接带入新对话作参考依据，形成越跑越准的企业资产台账。
  - **基于摩擦迭代模板**：只记录客观发生的重做、跳过与拒绝次数，帮负责人定位卡点并收敛下一版模板。
- **技能飞轮**
  - **技能瘦身回本质**：不再把「先做 A 再做 B」硬塞进万字提示词；流程边界交给成果流，`SKILL.md` 只装判断与手艺。
  - **个人沉淀可回流**：一线执行时改顺手的口径、脚本与经验，可直接提审合入企业技能池，不再锁死在个人终端。
  - **伴随模板协同演化**：删改成果流节点后可自动扫描并清理配套技能里的残留引用，减少规则打架。

</details>

---

## 用你手头最顺手的 Agent（MCP）

Pulla 内置标准 **MCP Server + 4 个 MCP Apps**，不强迫团队更换原有工具：

- **直连 Cursor、Claude Code、Codex、Antigravity** —— 在「我的设置 → 外部接入（MCP）」一键生成个人配置。
- **对话内原地弹出确认卡** —— 支持 MCP Apps 的宿主直接渲染进度与确认卡；纯文本终端自动附带同一条成果流的网页直链。
- **内置成果流技能包** —— 可一键安装 `pulla://skill/SKILL.md`，让外部 Agent 原生按 Pull 方式创建并执行成果流。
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
| [产品哲学](docs/PHILOSOPHY.md) | 从 Workflow 到 Resultflow（成果流）、假设一切皆混沌、适用边界 |
| [后 Workflow 时代（长文）](docs/POST_WORKFLOW.md) | 为什么现有三条路都卡壳，以及高频问题 Q&A |
| [快速开始与运维](docs/QUICKSTART.md) | 部署、升级、备份与健康探针 |
| [个人 Agent 接入（MCP）](docs/MCP_SERVER.md) | Cursor / Claude Code / Codex / Antigravity 与 MCP Apps 卡片 |
| [0.4 成果流办理与交接](docs/RESULTS_040.md) | 原件、并行读取、写回核对及升级复验 |
| [企业连接器开发](docs/CONNECTORS.md) | 域名白名单、加密凭证槽与 `.connector.json` 规范 |
| [账号与权限](docs/ACCOUNTS_AND_PERMISSIONS.md) | 5 类多选模块管理员、扁平分组与跨部门归档严格隔离 |
| [容器与安全](docs/CONTAINER_AND_SECURITY.md) | 本地与 Docker 账号隔离、Socket 代理与运行限制 |
| [系统架构](docs/ARCHITECTURE.md) | SQLite / PostgreSQL 双后端、Harness 边界与可复现脚本 |
| [版本更新记录](CHANGELOG.md) | 各版本变更记录 |

### 参与贡献

最容易上手的贡献方式是在 [`examples/connectors/`](examples/connectors/README.md) 提交零密钥的企业连接器包（`*.connector.json`），详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 为什么做 Pulla

过去两年在电商和供应链一线推 AI 落地时，我踩过几乎所有常见的坑：Workflow 越画越像蜘蛛网，一遇业务例外就崩；大 Skill 写了几千字，长任务一压缩注意力还是飘；把 Agent 关进后端状态机里，它又蠢得只剩填空。

但只要在个人终端里用过一次 Harness，谁都看得见那种效率爆炸。**我不相信企业落地只能二选一**——要么放任它裸奔，要么把它的手脚绑回流程图。

Pulla 做的是一件很朴素的尝试：建一个成果流（Resultflow），把「必须交出什么成果、什么时候才能碰外部系统」变成独立于对话的硬灯轨，其余所有怎么解题的自由，原封不动还给智能。它还在真实业务里持续打磨，如果你也正被碎裂的 Workflow 或失忆的长任务折磨，欢迎装起来跑一条成果流，或者来 [Issues](https://github.com/pulla-ai/pulla/issues) 直接拍砖。

*— 孟敏健 · Pulla 发起人*

---

## 许可证与上游声明

Pulla 采用 **Source-Available（非 OSI 开源协议）** 形式在 [Pulla 社区许可证 v1.0](LICENSE) 下发布（基于 Apache 2.0，附多租户商业托管/转售限制条款）；企业内部自部署与商用均免费。

- **上游 SDK 与预构建镜像再分发说明**：Pulla 的沙箱执行层与预构建 `pulla-runner` Docker 镜像内嵌了 `claude-agent-sdk` 及对应版本的 Linux Claude Code CLI 二进制文件。该部分组件的使用与再分发受 Anthropic 上游 SDK 许可及 [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms) 约束；自部署或二次分发镜像的团队需自行确认并遵守 Anthropic 相关条款。
- **第三方组件**：完整第三方依赖署名与许可清单见 [第三方组件声明](THIRD_PARTY_NOTICES.md)。
