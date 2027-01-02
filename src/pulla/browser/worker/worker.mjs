// Harness-owned browser worker. Playwright owns browser semantics; Node's REPL
// owns top-level await and persistent JavaScript bindings. No second LLM loop.
import readline from 'node:readline'
import { createRequire } from 'node:module'
import { BrowserRuntime } from './runtime.mjs'
import { BrowserKernel } from './kernel.mjs'

const require = createRequire(import.meta.url)
function playwright() {
  const candidates = [process.env.PULLA_PLAYWRIGHT_MODULE,
    'playwright-core', 'playwright',
    '/opt/node/lib/node_modules/playwright-core',
    '/opt/node/lib/node_modules/playwright']
  for (const candidate of candidates.filter(Boolean)) {
    try { return require(candidate) } catch { /* Try an installed driver. */ }
  }
  throw new Error('Playwright is not installed. Install the browser/package pair or set PULLA_PLAYWRIGHT_MODULE (cd src/pulla/browser/worker && npm install). No browser was started.')
}

let runtime
let kernel
let printed = []
let queue = Promise.resolve()
let busy = false
const readOnly = new Set(['help', 'tabs', 'downloads', 'network', 'console', 'response', 'status', 'observe', 'read', 'screenshot'])
const output = (value, flushed) => process.stdout.write(JSON.stringify(value) + '\n', flushed)

async function makeKernel() {
  const server = new BrowserKernel()
  server.workspace = runtime.workspace
  await server.initialize(runtime, (...args) => printed.push(args.map(format).join(' ')))
  return server
}
function format(value) {
  if (value === undefined) return ''
  if (typeof value === 'string') return value
  try { return JSON.stringify(value) } catch { return String(value) }
}
async function execute(code) {
  runtime.assertAgentControl()
  printed = []
  kernel ||= await makeKernel()
  if (!kernel.context.page || kernel.context.page.isClosed()) kernel.context.page = kernel.files.wrap(await runtime.page())
  const result = await kernel.evaluate(code)
  void runtime.saveStorage()
  const text = [...printed, format(result)].filter(Boolean).join('\n')
  return { output: await runtime.limit(text, 18000, 'browser-code'), state: await runtime.state(),
    ...(result?.mime?.startsWith('image/') ? { mime: result.mime, path: result.path } : {}),
    note: 'Code finished. Verify the intended page/file result before claiming completion.' }
}

async function dispatch(message) {
  if (message.op === 'initialize') {
    if (!runtime) {
      runtime = new BrowserRuntime(playwright(), message.params)
      runtime.onPipeClosed = shutdown
      runtime.onStateChange = () => {
        void runtime.state().then((state) => output({ state })).catch(() => {})
      }
    }
    return { initialized: true }
  }
  if (!runtime) throw new Error('Browser runtime has not been initialized')
  // The account shares a browser. A preview must never redirect an in-flight
  // download or a script's workspace to the viewer's scratch directory.
  if (message.params?._file_policy) {
    if (kernel && kernel.workspace !== message.workspace) { kernel.close(); kernel = undefined }
    runtime.filePolicy = message.params._file_policy
    if (message.workspace) runtime.workspace = message.workspace
  }
  if (message.op === 'preview') {
    const params = message.params || {}
    // Don't change the page layout under an in-progress Agent action.
    const frame = await runtime.preview(busy ? { ...params, width: 0, height: 0 } : params)
    return { ...frame, busy }
  }
  if (message.op === 'human') return runtime.human(message.params || {})
  if (message.op === 'status') return { ...(await runtime.state()), busy }
  if (message.op === 'takeover') {
    if (busy) return { busy: true, error: '当前浏览器操作尚未结束，请稍后接管。' }
    runtime.control = 'human'
    await runtime.saveTabs()
    return runtime.state()
  }
  if (message.op === 'release') {
    await runtime.saveStorage(true)
    runtime.control = 'agent'
    runtime.reason = ''
    await runtime.saveTabs()
    return runtime.state()
  }
  if (message.op === 'ui_select') {
    const page = await runtime.page(message.params.tab)
    await runtime.selectTab(page)
    return runtime.state()
  }
  if (message.op === 'ensure_view') {
    if (busy) return { busy: true, error: '当前浏览器操作尚未结束，请稍后接管。' }
    await runtime.page()
    return runtime.state()
  }
  busy = true
  try {
    if (!['help', 'tabs', 'downloads', 'network', 'console', 'response', 'close'].includes(message.op)) {
      // An explicit same-tab open supersedes the saved URL. Don't first
      // navigate to a recovered page that can redirect over the new request.
      await runtime.ensure({ restore: message.op !== 'open' || message.params?.new_tab === true })
      if (message.op !== 'handoff' && !readOnly.has(message.op)) {
        runtime.control = 'agent'
        runtime.reason = ''
        await runtime.saveTabs()
      }
      output({ state: await runtime.state() })
    }
    if (message.op === 'execute') return await execute(message.params.code)
    if (message.op === 'close') {
      await runtime.close()
      kernel?.close()
      kernel = undefined
      return { closed: true }
    }
    const result = await runtime.perform(message.op, message.params || {})
    if (message.op === 'handoff') await runtime.saveTabs()
    if (['open', 'act', 'upload', 'drag', 'zoom', 'pip'].includes(message.op)) void runtime.saveStorage()
    return { ...result, state: await runtime.state() }
  } finally { busy = false }
}

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
input.on('line', (line) => {
  let message
  try { message = JSON.parse(line) } catch { return }
  const run = async () => {
    try { output({ id: message.id, result: await dispatch(message) }) }
    catch (error) {
      output({ id: message.id, error: String(error.message || error),
        state: runtime ? await runtime.state().catch(() => ({})) : {},
        guidance: ['human', 'preview', 'ensure_view'].includes(message.op) ? undefined : 'Inspect the current page. A timeout is not proof that an action failed; do not blindly resubmit. Browser.execute uses real Playwright APIs; browser helpers are listed by help.' },
      // Deliver the launch error before the worker exits and releases its pipes.
      runtime?.retireAfterResponse ? shutdown : undefined)
    }
  }
  if (['status', 'takeover', 'release', 'ui_select', 'preview', 'human'].includes(message.op) || (message.op === 'ensure_view' && runtime?.context)) void run()
  else queue = queue.then(run, run)
})
function shutdown() {
  // A stuck Chrome launch must not ignore SIGTERM or hold the Agent turn open.
  const force = setTimeout(() => process.exit(1), 2500)
  force.unref()
  Promise.resolve(runtime?.close?.())
    .catch(() => {})
    .finally(() => {
      clearTimeout(force)
      process.exit(0)
    })
}
input.on('close', shutdown)
process.on('SIGTERM', shutdown)
process.on('SIGINT', shutdown)
