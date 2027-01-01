# 从个人 Agent 接入 Pulla

1. 用自己的账号打开 **我的设置 → 外部接入（MCP）**，填写设备备注和有效期，点击 **生成接入配置**。需要在 Agent 中管理模板、连接器或技能的管理员可以勾选管理权限。
2. 在 **我的接入凭证** 中展开对应设备，点击 **复制接入配置**，把指令和 JSON 一起粘贴到个人 Agent 对话框。云端 Agent 需要能够访问企业 HTTPS 地址。管理员可以用 `PULLA_MCP_PUBLIC_URL` 指定反向代理后的公开地址。
3. 支持本地 Skills 的客户端可以读取 `pulla://skill/SKILL.md`，安装名为 `pulla` 的技能。所有客户端均可按需读取 `pulla:template-philosophy` Prompt。
4. 让 Agent 调用 `pulla_whoami`，核对账号和可见模板数量。返回的 `skills` 附上前 20 项已启用技能的元数据。设置页会显示最近连接的客户端。有效凭证的配置会加密保存，重新登录后仍可展开和复制。旧版凭证首次展开时会生成可复制的接入值，原客户端可以继续使用。两者共享同一份权限、有效期和吊销状态。修改密码后需重新生成凭证。

个人凭证可执行成果流（Resultflow）、提交原件、查阅有权访问的归档、保存个人技能。客户端的 Prompts 会列出可用的团队方法。每份交付文件最多 64 MiB，支持文本和 Base64 二进制。管理凭证只开放该账号当前持有的模块权限，角色调整后立即生效。

支持 MCP Apps 的宿主会显示成果流进度、外部写入核对、模板发布或管理卡。本人在卡片上核对预览，点击即可确认。Pulla 在服务端校验身份、权限和当前修订，外部写入还会核对预览摘要。需要逐卡授权的企业可设置 `PULLA_MCP_STRICT_CARD_PAIRING=1`，首次确认时登录网页配对，授权绑定该接入凭证、业务对象和卡片，有效期为 15 分钟。外部系统回执未知时可只读核对或登记人工核实结果。纯文本客户端可直接打开工具返回的 Pulla 网页链接，登录后在同一条成果流或草稿上继续。

客户端对配置文件的格式和 MCP Apps 的支持各有差异。在 Cursor、Claude Code 或 Antigravity 中，以客户端支持的方式添加 HTTP 服务地址 `/mcp` 和生成的 Bearer 请求头。请只把包含凭证的配置交给你信任的客户端。连接器需要个人身份时，在 **我的设置 → 系统凭证** 选择企业系统并填写对应环境的凭证。

## 查询与交付

- `pulla_list_templates` 支持 `query`、`offset`、`limit`（默认 20，最多 50）。多条命中默认返回摘要，按 `next_offset` 翻页，用 `kind` 或 `detail=true` 取完整要求。模板关键词、技能关键词均可只给业务短词。
- `pulla_search_orders(q=...)` 默认查本人进行中的成果流。查企业台账用 `scope=enterprise`。`status` 支持 `active`（默认）、`in_progress`、`pending`、`goal_met`、`all`，还可按 `kind`、`domain`、`tag` 筛选，按 `offset` 和 `limit` 翻页。同事进行中的记录仅显示授权范围内的摘要，`can_open=false` 时无法打开详情或读取文件。`pulla_search_archive` 只查可见归档。
- 两种台账列表默认每页 30 条，最多 100 条。模板与台账列表返回 `total`、`offset`、`limit`、`more` 和 `detail`。还有下一页时将 `next_offset` 用作新的 `offset`。多条命中默认给简表，仅一条命中默认展开。`detail=true` 展开本页，`detail=false` 强制简表。完整业务结论可从展开行或单据详情查看。
- `pulla_list_skills` 列出本账号已启用的技能。`pulla_read_skill` 优先按 `name` 读取，也接受当前可读范围内唯一的完整标题。重名时返回候选 `name`。附上本人有权办理的 `order_id` 时还可以读取该单关联的方法，名称见 `current.linked_skills`。开单卡不加载正文，读取不会自动安装。企业技能的 `version` 是实际读取版本，`mandatory`、`follow_latest` 和 `pin_version` 区分强推、跟随与钉版。网页会话中的工作区草稿不对外部 MCP 开放，也不计入企业技能读取次数。
- 多条可用路线缺少明确选择时，用 `scope.route` 指定。模板明确声明的选择规则、唯一适用路线和只能走一条路线的终点可直接确定路线。查看、发起、切换与刷新成果流都不会替办理人请求外部数据。
- 仅查当前事实时，`pulla_list_templates(kind)` 返回可直接读取的 `read_sources`。调用 `pulla_query_source(kind, step, scope, handler, proposal)` 不创建成果流，不归档。多路线传 `scope.route`，多来源传 `handler`。只开放该路线首步中无需前序原件的读取。沿用模板权限、必填字段和参数绑定。返回的 `evidence` 保留接口内容，`http_status` 是传输状态，`captured_at` 是取证时间。
- 在成果流内需要查询时调用 `pulla_submit_step` 并提供 `proposal`，无参数传 `{}`。同一步有多份适用原件时，从 `action_params.proposal_schema` 选择来源。比如 `{"amount.receipt_id":"rcpt_…"}` 表示用该份原件中的金额，参数名里的点是字段名的一部分。
- `pulla_submit_step`、`pulla_prepare_action` 应传最近核对的顶层 `revision`。兼容旧客户端首次填写空文件槽；替换已有交付必须带修订。若发生冲突，请先读取最新状态并核对，不要盲目重试。`submitted_receipt` 只证明本次收件，用其 `recorded_revision` 和 `files` 核对。后续操作或并发编辑可能使顶层修订更新。
- 超过 8 步的成果流提交默认返回重点步骤、进度、例外和完整链接；传 `compact=false` 或调用 `pulla_get_order` 可看全貌。`pulla_get_order` 也可传 `compact=true` 看重点；查历史原件传 `revision` 和 `filename`。
- `pulla_get_order`、展开的在办列表和归档会区分业务结论 `result_conclusion` 与传输摘要 `transport_summary`。没有人或 Agent 写下结论时，前者留空。旧客户端仍可用 `result_summary` 看合并摘要，`result_summary_step` 标明来源步骤。`result_sources` 列出已采纳的回执来源。当前步骤的 `current.received` 列出当前回执和已采纳回执，`current.unread_sources` 列出尚无回执的可选来源。重做前的历史回执仍可在步骤详情查阅。先核对原件，再决定是否补查。只需要进度时传 `compact=true`。
- 模板的每项 `expected_files` 都需要独立原件。例如 `["报告.pdf|报告.docx", "数据.xlsx"]` 需要一份报告和一份数据表。草稿中的 `warnings` 供核对，`issues` 会阻止发布。
- 需要跳过当前必经步骤时，由本人在卡片「调整步骤」中填写理由并确认。精简视图也保留 `skip_reason`。
- 查原件用 `pulla_get_order`，带上 `order_id` 和 `filename`，可用 `step` 限定步骤。未采纳的回执文件也可读取，读取不会采纳。若同名原件内容不同，按回执、修订与完整 `sha256` 选定，再传 `sha256`。完整原件的 `file.representation` 为 `original`，看 `content_text` 或 `content_base64`。带 `offset=0` 或表格参数会返回 `preview`，正文在 `file.text`，按 `file.next_offset` 续读。历史修订每页沿用相同 `revision`。
- Excel 用 `sheet`、`offset`、`column` 选择工作表、行和列，均从 0 开始。`file.sheets` 列出工作表，`rows` 与原表行号 `row_numbers` 一一对应。每页最多 201 行、40 列，可传 `row_limit` 和 `column_limit` 缩小范围。保持行偏移不变按 `next_column` 向右翻，按 `next_offset` 向下翻时从第 0 列重新查看。用 `find` 搜索选中工作表的所有列，翻页时保留搜索词。公式读取文件保存的缓存值。

有来源会话的成果流，获准查看归档的人也可以阅读来源会话全部用户与助手正文，包括启动前和归档后的补充。外部 MCP 独立启动不会自动上传个人 Agent 的聊天记录。

## 外部写入与回执

同一步有多个独立读取来源时，可以一次调用 `pulla_submit_step`。以下示例中的标识和修订号应换成实际值。

```json
{
  "order_id": "example",
  "step": "proof",
  "revision": 3,
  "reads": [
    {"handler": "oms_lookup", "proposal": {"order_no": "SO-28144"}},
    {"handler": "erp_lookup"}
  ]
}
```

`reads` 支持 1 至 12 项，仅限本步读取能力，与顶层 `proposal`、`handler`、`files`、`receipt_ids` 分开使用。每项 `read_results` 返回 `receipt_id` 或调用错误。MCP 工具协议报错标为 `protocol_error`，HTTP 业务返回按原文交给调用方。相同查询的最新有效重查返回内容发生变化时，旧回执给出 `newer_receipt_id`（若重查内容相同或重查失败/截断则不阻断）。确有必要引用已被新内容替代的旧回执时，采纳请求需带 `confirm_stale_receipt=true`（`stale_receipt_note` 为可选说明）。

1. 同一步有多项能力时用 `handler` 指定。读取用 `pulla_submit_step(proposal=...)`，写入用 `pulla_prepare_action` 生成预览。只有需要在本步连续办理时才传 `keep_open=true`。
2. 本人可在卡片上确认单次执行，或明确授权本步后续写入。即使已有授权，普通预览仍只生成预览。Agent 需在 `step_auto_active=true` 时明确传 `execute_if_authorized=true` 才会直接执行。本人可在卡片撤销，离开本步后授权自动失效。批量执行记录为 `step_authorized`。筛选预览只影响显示，确认仍会提交全部记录。部分提交需先改参数并重新预览。
3. `receipt` 只说明收到了回包。核对原文后，办理人可在卡片勾选回执，Agent 可用 `pulla_submit_step(receipt_ids=...)` 采纳。采纳时传 `keep_open=true` 可继续办理，完成时只需再传 `order_id`、`step`、最新 `revision`，也可在卡片上完成。无需重复调用外部能力。
4. 当前写入已有回执仍需追查时，可用原 `request_id` 调 `pulla_reconcile_action` 只读对账。核对后选择要采纳的回执。本人可在卡片恢复移出的步骤。如有未决外部请求，先核实已有回执，避免重复写入。整体交付状态看 `delivery_state`。

`external_requests` 按请求号列出是否收到、是否采纳及人工核实结果。`external_attempt_count` 是发出请求数，`external_adopted_count` 和兼容字段 `external_write_count` 统计已采纳的写回记录。详情与台账的 `external_error_count` 统计已完成步骤中采纳的写入回执里 HTTP 400 及以上或 MCP 协议报错的数量。归档时 `outcome.flags` 会标记 `protocol_error`。未采纳的旧回执仍保留原文，不计入该数量。请依据原始回执或只读复查结果说明业务是否实际生效。`manual_resolution=unknown` 表示没有登记人工核实结论。

## 按需查阅和复查

用 `pulla_search_archive` 按业务关键词或模板找前例。指定 `order_id` 默认返回归档详情，加上 `view="process"` 按时间查看有权读取的办理过程。可选 `step` 筛选有该步骤标记的记录。长记录按返回的 `next_offset` 继续，单页可能少于 `limit`。原件用 `pulla_get_order` 按修订和摘要取回。

过程视图包含当时的要求、可见正文、已记录的操作与失败摘要、修订、文件和回执引用。工具摘要带 `representation="summary"`。没有来源对话或可共享工具记录时，对应字段 `dialogue` 或 `tool_records` 为 `unavailable`。删除来源会话后可用原有留存副本。个人终端日志及外部客户端未上传的聊天不会补录。翻阅历史不会复制文件、授权或重放请求。

归档详情中的 `post_archive_updates` 给出归档后新增对话的消息数、最近时间。用 `pulla_search_archive(order_id, view="updates")` 分页查阅。只计入本单归档后从用户下一次发言开始的用户和助手正文。原件和修订保留原样。该提示不判断是否有业务更正。

确认期间卡片会显示进度。提交出错时卡片只读查单，暂时无法核对时保留重新查单入口，不自动重发。尚未发送的步骤若标有 `can_close_without_write`，本人可选择保留前序交付，移除本步及后续步骤并归档。

`pulla_refresh_snapshot(order_id, step)` 用本人已完成且查询条件可重现的系统读取步骤，只读复查当前来源。多能力步骤可指定 `handler`。同一来源有多份查询时传 `receipt_id` 选定一份，沿用该次实际查询条件。无法还原的文件参数需要重新提供原件。返回 `original`、本次取证时间 `captured_at` 和原始依据 `evidence`。原件、预览和修订保持不变。采集时间和资料反映的业务时点可能不同。是否需要重新取证、如何验证本次交付由 Agent 依据任务判断。

## 从现有对接创建成果流能力

拥有连接器管理权限且已为接入凭证开放管理工具的用户，可以让个人 Agent 用 `pulla_connector_manage` 建立企业系统目录、登记已接通的 HTTP MCP 源、按系统标识保存所需能力，并在卡片上用测试环境试跑。用 `op=get` 查看能力的协议、调用目标和最近试跑时间。目标仅显示工具名或方法与路径，省略请求头、查询参数与脚本。连接器专用源供成果流封印调用，日常对话的可订阅 MCP 清单独立维护。

- `register_mcp_source` 默认同步工具，传 `source.sync=false` 只保存配置。`inspect_mcp_source` 用 `source.name` 查询已登记的专用源，可按 `query` 过滤，传 `tool_name` 查看完整工具入参。
- `probe` 用测试环境临时查询 HTTP、MCP 或 Python 能力，不会保存为正式能力。返回内容交给 Agent 或办理人判断。`get` 返回共享凭证和当前本人凭证的配置状态，密钥仍在网页填写。
- 同一系统另存能力时，在 `capability` 内传 `clone_from`、新的 `name` 和需要覆盖的 `spec` 字段，原能力不变，副本需要试跑。留意 `ignored_fields` 和 `warning`，核对试跑的参数和脱敏请求。
- `batch_save` 每次最多 30 项，结果分别列出保存项和失败项。`test_readonly=true` 只试跑无必填参数的读取能力。更新系统或能力时可将对应 `updated_at` 作为 `expected_updated_at` 传回，避免覆盖并发编辑。
- `bind` 需要连接器和模板两项管理权限。提供 `connector_id` 或 `connector_slug`，以及已试跑的 `capability_name`、`template_id`、`draft_no`、`step` 和必要的 `input_bindings`。默认追加，`replace=true` 替换本步原有能力。

`pulla_template_draft` 的 `create` 创建空草稿。可以用 `save` 保存完整草稿，也可以用 `upsert_step` 传 `lamp.id` 和改动字段，`remove_step` 指定 `step`，`reorder` 指定 `route` 和完整顺序 `steps`。修改带当前 `draft_no`。版本冲突时用 `pulla_template_insights` 读取最新草稿，保留其他人的改动。发布与试跑各自单独操作。

连接器目录可带 `query`、`offset` 和 `limit`。连接器管理员用 `pulla_connector_manage(op="last_trial", connector_slug=…, capability_name=…)` 读取本人最近一次该能力的测试记录。具备相应模板权限时，`pulla_template_insights(template_id=…, trial_handler=…)` 可读取本人该处理器的试跑。记录含试跑时间、参数与可见原文，已配置的凭据值会被遮盖。通过源配置检查的试跑带配置摘要，检查阶段失败会标明未发出请求。查阅不会再次请求外部系统。记录只反映当时的一次样例，当前能否发布仍看最新草稿。

涉及留档、交接、定期核对或外部写入时，个人 Agent 可以先查已发布成果流模板，询问是否启动执行。设计新模板时，先商定哪些真实文件必须交齐、哪些写入需要本人核对。调查、计算与整理方式由办理人决定。模板管理员可用 `pulla_template_insights` 查看草稿与当前发布版本的 `draft_diff`，在卡片上逐步预演、采纳模拟回执并确认发布。预演使用模拟能力和模拟补件，不访问真实业务系统。连接器试跑会访问测试系统。
