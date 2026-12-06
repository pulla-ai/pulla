---
name: browser
title: 内置浏览器用法
description: 需要操作网页时加载：打开页面、填表单、登录、点击、下载、截图、跨页调查，或页面要执行 JavaScript 才有内容。已有 Browser / BrowserExecute 时本技能只是用法参考，不是使用它的前提。只查公开文字先用 SearchWeb / FetchWeb；做公开资料核实用 web-research。
---

# 内置浏览器

当本会话提供 `Browser` 与 `BrowserExecute` 时，它们共享同一台账号级 Chrome 浏览器、持久登录态（`accounts/<actor>/browser/`）、标签页和本会话工作目录。它是平台提供的独立浏览器，不继承用户本机桌面浏览器的登录态，也不能代替企业工单去写回或关单。

## 快速开始

- `Browser({action:"open", params:{url:"https://example.com"}})` 默认复用当前活动标签页，返回页面语义视图和控件引用。
- 只有需要同时保留旧页面时才传 `params.new_tab=true`（代码里是 `browser.open(url, {new_tab:true})`）。最多开到 8 个标签页，到了上限会报错并列出现有标签，先关掉不用的再开，平台不会替你关。
- `Browser({action:"help"})` 查看内置辅助接口。

复杂交互用 `BrowserExecute` 一次跑完，变量跨调用保留（推荐用 `var`），支持顶层 `await`，最后一个表达式的值即为返回结果（顶层不要写 `return`）：

```javascript
var p = await browser.page()
await p.getByLabel('检索词').fill('政策')
await p.getByRole('button', { name: '查询' }).click()
await p.locator('.results').waitFor()
await browser.observe({ scope: '.results' })
```

只使用实际观察过的名称、引用或选择器。能确定的连续动作、条件等待和一次最终观察合并在同一次 `Browser.act({actions:[...], observe:true})` 或 `BrowserExecute` 里。等待可见元素、网址、文字或 `load`/`domcontentloaded`，**不要等待 `networkidle`**（长轮询或 SSE 页面会一直挂到超时）。

`observe`/`read`/`screenshot`/`act` 都支持 `frame`。canvas、图表、虚拟列表等需要截图或滚动确认，不能以“未见 DOM”推断不存在。

## 超时与长任务

网页导航默认等待 `domcontentloaded` 最多 30 秒。网页加载超时会返回错误并保留浏览器，可用 `status` 查看，再换网址或按需要重试；不能将超时报成打开成功。

`Browser` 和 `BrowserExecute` 整次调用默认 120 秒，顶层参数 `timeout_s` 可调到 900 秒。只有整次调用超过这个上限或用户停止本轮后，浏览器进程才会重启：JS 变量和未提交表单会丢失，下一次调用会尝试恢复已保存的登录状态和当前活动页网址（其余标签页列在 `unrestored_tabs`）。

翻页抓取等长循环，边跑边把进度和已拿到的数据写进工作目录文件；预估耗时较长时调大 `timeout_s` 或拆成多段调用。重启后先检查页面状态，不要盲目重放未确认结果的提交。

## 操作、文件与诊断

- 常用动作：`click`、`double_click`、`right_click`、`hover`、`wheel`、`drag`、`zoom`、`pip`、`fill`、`type`、`check`、`select`、`press`、`scroll`、`upload`、`wait`。结果中的 `verified` 只在页面确实变化时为真，点击成功不等于业务成功。
- 截图：在 `BrowserExecute` 中让最后一行返回 `await browser.screenshot({...})` 或直接调用 `Browser({action:"screenshot"})`，会返回内嵌图片并保存到工作目录。
- 上传与下载：上传可用 `Browser({action:"upload", params:{role:"button", name:"选择文件", files:["/实际路径"]}})`。下载自动落入本会话目录 `download/`，点击下载后用 `Browser({action:"downloads", params:{wait:true}})` 核对保存结果，再交由 Python 或文件工具分析。
- 原生弹窗默认自动关闭（`beforeunload` 自动接受）避免卡死；如需接受或填写 `prompt`，先调用 `Browser({action:"dialog", params:{accept:true, text:"..."}})`。
- `network` / `response` / `console` 用于排查请求与脚本错误；不要凭单个 403/412 臆测反爬机制。

## 人工接管登录

遇到登录、验证码或需要用户本人选择时，调用 `Browser({action:"handoff", params:{reason:"说明需要用户完成什么"}})`，提示用户在右侧浏览器窗格操作。handoff 立即返回，不占用工具等待；用户完成后可直接说“继续”，也可点“让助手继续”。先 `observe`/`read` 确认页面再操作，控制权会自动接回。登录态由账号浏览器保存。

不要在命令行里另起 `playwright-cli` 或第二套浏览器。

## 控制权与网络诊断

打开浏览器只是启动画面，不会锁住助手。用户接管时仍可用 observe/read/screenshot 观察；下一次实际操作会自动接回控制，无需用户先点交还。handoff 立即返回，等当前用户表示完成或页面有明确完成证据后再继续，不要循环等待或打断用户输入。

页面 evaluate 最长 15 秒；超时会关闭该标签页停止脚本，浏览器仍可继续使用。页面内 fetch 使用 AbortSignal.timeout(5000)，不要串行无上限地探测站点。优先用 pulla-netcheck 诊断容器网络；no-cors 的 opaque 响应不能用于证明网站可用。
