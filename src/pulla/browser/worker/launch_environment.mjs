// Default the harness browser to a Chinese desktop Chrome environment.
// Official Chrome is started as a normal desktop process (user-data-dir +
// remote debugging), and Playwright attaches over CDP only as the control
// channel. These are first-party Chromium flags and process settings, not a
// third-party stealth plugin and not site-specific challenge handling.

import {
  access as fsAccess,
  mkdir as fsMkdir,
  readFile as fsReadFile,
  readlink as fsReadlink,
  unlink as fsUnlink,
  writeFile as fsWriteFile,
} from 'node:fs/promises'
import { spawn as defaultSpawn } from 'node:child_process'
import { execFile } from 'node:child_process'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { promisify } from 'node:util'
import { connectInheritedChrome } from './windows_pipe.mjs'

const execFileAsync = promisify(execFile)

export const DEFAULT_LOCALE = 'zh-CN'
export const DEFAULT_TIMEZONE = 'Asia/Shanghai'
export const DEFAULT_LANGUAGES = Object.freeze(['zh-CN', 'zh', 'en-US', 'en'])
export const DEFAULT_ACCEPT_LANGUAGE = 'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7'
export const AUTOMATION_SWITCH = '--enable-automation'
export const AUTOMATION_CONTROLLED_FLAG = '--disable-blink-features=AutomationControlled'
export const LAUNCH_TIMEOUT_MS = 45_000
export const DEFAULT_STEALTH_EXTENSION_PATH = '/opt/pulla/chrome-extensions/stealth'
export function hostEnv(env, name) {
  return env?.[`PULLA_${name}`]
}
export const LOAD_EXTENSION_FEATURE = 'DisableLoadExtensionCommandLineSwitch'
// Chrome's built-in page translation rewrites the DOM (body.innerText) into the
// UI language, so an English page would be read back in Chinese. Disable it by
// default for every site: feature flag + profile pref (translate.enabled=false).
export const TRANSLATE_FEATURE = 'Translate'
export const DEFAULT_DISABLED_FEATURES = Object.freeze([TRANSLATE_FEATURE])
export const DEFAULT_PROFILE_PREFERENCES = Object.freeze({ translate: Object.freeze({ enabled: false }) })
export const LINUX_GOOGLE_CHROME_PATHS = Object.freeze([
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
  '/usr/bin/google-chrome-stable',
  '/usr/bin/google-chrome',
  '/opt/google/chrome/chrome',
])
export const MAC_GOOGLE_CHROME_PATHS = Object.freeze([
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
])
const PROFILE_LOCK_FILES = Object.freeze([
  'DevToolsActivePort',
  'SingletonLock',
  'SingletonCookie',
  'SingletonSocket',
])

export function parseChromeVersion(text) {
  const match = String(text || '').match(/(\d+\.\d+\.\d+\.\d+)/)
  return match?.[1]
}

export function desktopChromeUserAgent(version, { platform = process.platform, arch = process.arch } = {}) {
  if (!version) return undefined
  let os
  if (platform === 'darwin') os = 'Macintosh; Intel Mac OS X 10_15_7'
  else if (platform === 'win32') os = 'Windows NT 10.0; Win64; x64'
  else os = arch === 'arm64' ? 'X11; Linux aarch64' : 'X11; Linux x86_64'
  return `Mozilla/5.0 (${os}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${version} Safari/537.36`
}

export function languageListFor(locale = DEFAULT_LOCALE) {
  if (!locale || locale === DEFAULT_LOCALE) return [...DEFAULT_LANGUAGES]
  const languages = [locale]
  const base = String(locale).split('-')[0]
  if (base && !languages.includes(base)) languages.push(base)
  if (!languages.includes('en-US')) languages.push('en-US')
  if (!languages.includes('en')) languages.push('en')
  return languages
}

export function acceptLanguageFor(locale) {
  if (!locale || locale === DEFAULT_LOCALE) return DEFAULT_ACCEPT_LANGUAGE
  const languages = languageListFor(locale)
  return languages.map((item, index) => (index === 0 ? item : `${item};q=${Math.max(1 - index * 0.1, 0.1).toFixed(1)}`)).join(',')
}

export function environmentInitScript({ language = DEFAULT_LOCALE, languages = languageListFor(language) } = {}) {
  return [
    `Object.defineProperty(navigator, 'webdriver', { configurable: true, enumerable: true, get: () => false });`,
    `Object.defineProperty(navigator, 'language', { configurable: true, enumerable: true, get: () => ${JSON.stringify(language)} });`,
    `Object.defineProperty(navigator, 'languages', { configurable: true, enumerable: true, get: () => Object.freeze(${JSON.stringify(languages)}) });`,
  ].join('\n')
}

export async function resolveChromeExecutable(config = {}, {
  platform = process.platform,
  access = fsAccess,
  chromiumExecutablePath,
} = {}) {
  if (config.executable) return config.executable
  const candidates = platform === 'linux' ? LINUX_GOOGLE_CHROME_PATHS : platform === 'darwin' ? MAC_GOOGLE_CHROME_PATHS : []
  if (candidates.length) {
    for (const candidate of candidates) {
      try {
        await access(candidate)
        return candidate
      } catch { /* Try the next official Chrome path. */ }
    }
  }
  if (typeof chromiumExecutablePath === 'function') {
    try { return chromiumExecutablePath() } catch { return undefined }
  }
  return undefined
}

export async function detectChromeVersion(executable, { execFile = execFileAsync } = {}) {
  const fromPath = parseChromeVersion(executable)
  if (!executable) return fromPath
  try {
    const { stdout, stderr } = await execFile(executable, ['--version'], { timeout: 5000 })
    return parseChromeVersion(`${stdout}\n${stderr}`) || fromPath
  } catch {
    return fromPath
  }
}

export function chromeProcessEnv(base = process.env, { timezoneId = DEFAULT_TIMEZONE } = {}) {
  // Keep LANG/LC_ALL on a locale that exists in slim container images (C.UTF-8).
  // Chrome UI language comes from --lang/--accept-lang; TZ avoids CDP timezone
  // emulation. LANGUAGE helps child processes that ignore --lang.
  return {
    ...base,
    TZ: timezoneId || DEFAULT_TIMEZONE,
    LANGUAGE: 'zh_CN:zh:en_US:en',
    LANG: base.LANG || 'C.UTF-8',
    LC_ALL: base.LC_ALL || 'C.UTF-8',
    XDG_SESSION_TYPE: base.XDG_SESSION_TYPE || 'x11',
  }
}

export function resolveChromeSandbox({
  platform = process.platform,
  env = process.env,
  canUnshare,
} = {}) {
  if (hostEnv(env, 'CHROME_SANDBOX') === '1' || hostEnv(env, 'CHROME_NO_SANDBOX') === '0') {
    return { enabled: true, reason: 'configured' }
  }
  if (hostEnv(env, 'CHROME_NO_SANDBOX') === '1') {
    return { enabled: false, reason: 'configured' }
  }
  if (platform !== 'linux') return { enabled: true, reason: 'host-default' }
  if (canUnshare === true) return { enabled: true, reason: 'namespaces-available' }
  if (canUnshare === false) return { enabled: false, reason: 'namespaces-unavailable' }
  return { enabled: false, reason: 'linux-container-default' }
}

export async function probeUserNamespace({ execFile = execFileAsync } = {}) {
  try {
    await execFile('unshare', ['--user', '--map-root-user', 'true'], { timeout: 2000 })
    return true
  } catch {
    return false
  }
}

function windowSizeFromArgs(args = []) {
  const found = args.find((arg) => String(arg).startsWith('--window-size='))
  return found ? String(found).slice('--window-size='.length) : '1280,720'
}

export async function resolveStealthExtensionPath({
  env = process.env,
  access = fsAccess,
  defaultPath = DEFAULT_STEALTH_EXTENSION_PATH,
} = {}) {
  const raw = hostEnv(env, 'CHROME_STEALTH_EXTENSION')
  if (raw === '0' || raw === 'off' || raw === 'false') return undefined
  const dir = raw && raw !== '1' && raw !== 'on' && raw !== 'true' ? raw : defaultPath
  try {
    await access(path.join(dir, 'manifest.json'))
    return dir
  } catch {
    return undefined
  }
}

export function mergeDisableFeatures(args = [], features = []) {
  const prefix = '--disable-features='
  const wanted = []
  const rest = []
  for (const raw of args) {
    const arg = String(raw)
    if (arg.startsWith(prefix)) {
      for (const item of arg.slice(prefix.length).split(',')) {
        const name = item.trim()
        if (name && !wanted.includes(name)) wanted.push(name)
      }
    } else {
      rest.push(arg)
    }
  }
  for (const name of features || []) {
    if (name && !wanted.includes(name)) wanted.push(name)
  }
  // Chrome keeps only the last --disable-features switch, so emit exactly one.
  if (wanted.length) rest.push(`${prefix}${wanted.join(',')}`)
  return rest
}

function mergePrefs(target, defaults) {
  const out = target && typeof target === 'object' && !Array.isArray(target) ? { ...target } : {}
  for (const [key, value] of Object.entries(defaults || {})) {
    if (value && typeof value === 'object' && !Array.isArray(value)) out[key] = mergePrefs(out[key], value)
    else out[key] = value
  }
  return out
}

export async function seedProfilePreferences(profile, {
  preferences = DEFAULT_PROFILE_PREFERENCES,
  readFile = fsReadFile,
  writeFile = fsWriteFile,
  mkdir = fsMkdir,
} = {}) {
  if (!profile) return undefined
  const dir = path.join(profile, 'Default')
  const file = path.join(dir, 'Preferences')
  let current = {}
  try {
    current = JSON.parse(await readFile(file, 'utf8')) || {}
  } catch { /* Missing or unreadable profile prefs: start fresh. */ }
  const merged = mergePrefs(current, preferences)
  await mkdir(dir, { recursive: true })
  await writeFile(file, JSON.stringify(merged))
  return merged
}

export function withExtensionLaunchArgs(args = [], extensionDirs = []) {
  const dirs = [...new Set((extensionDirs || []).filter(Boolean).map(String))]
  if (!dirs.length) return [...args]
  const result = [...args]
  const featureFlag = `--disable-features=${LOAD_EXTENSION_FEATURE}`
  const featuresIdx = result.findIndex((arg) => String(arg).startsWith('--disable-features='))
  if (featuresIdx === -1) {
    result.push(featureFlag)
  } else {
    const value = String(result[featuresIdx]).slice('--disable-features='.length)
    const parts = value.split(',').map((item) => item.trim()).filter(Boolean)
    if (!parts.includes(LOAD_EXTENSION_FEATURE)) parts.push(LOAD_EXTENSION_FEATURE)
    result[featuresIdx] = `--disable-features=${parts.join(',')}`
  }
  const joined = dirs.join(',')
  const loadPrefix = '--load-extension='
  const exceptPrefix = '--disable-extensions-except='
  const loadIdx = result.findIndex((arg) => String(arg).startsWith(loadPrefix))
  if (loadIdx === -1) result.push(`${loadPrefix}${joined}`)
  else {
    const existing = String(result[loadIdx]).slice(loadPrefix.length).split(',').filter(Boolean)
    result[loadIdx] = `${loadPrefix}${[...new Set([...existing, ...dirs])].join(',')}`
  }
  const exceptIdx = result.findIndex((arg) => String(arg).startsWith(exceptPrefix))
  if (exceptIdx === -1) result.push(`${exceptPrefix}${joined}`)
  else {
    const existing = String(result[exceptIdx]).slice(exceptPrefix.length).split(',').filter(Boolean)
    result[exceptIdx] = `${exceptPrefix}${[...new Set([...existing, ...dirs])].join(',')}`
  }
  return result
}

export function desktopChromeLaunchArgs({
  executable,
  locale = DEFAULT_LOCALE,
  languages = languageListFor(locale),
  profile,
  remoteDebuggingPort = 0,
  headless = false,
  sandbox = { enabled: false },
  platform = process.platform,
  windowSize,
  proxy,
  extraArgs = [],
  extensions = [],
  disabledFeatures = DEFAULT_DISABLED_FEATURES,
} = {}) {
  const size = windowSize || windowSizeFromArgs(extraArgs)
  const args = []
  if (profile) args.push(`--user-data-dir=${profile}`)
  if (remoteDebuggingPort === null) args.push('--remote-debugging-pipe')
  else args.push(`--remote-debugging-port=${remoteDebuggingPort}`, '--remote-debugging-address=127.0.0.1')
  args.push(
    `--lang=${locale}`,
    `--accept-lang=${(languages || languageListFor(locale)).join(',')}`,
    AUTOMATION_CONTROLLED_FLAG,
    `--window-size=${size}`,
    '--window-position=0,0',
    '--no-first-run',
    '--no-default-browser-check',
    '--hide-crash-restore-bubble',
    '--disable-session-crashed-bubble',
  )
  // Windows Edge exits during DevTools startup without this switch.
  if (platform === 'win32' && path.win32.basename(executable || '').toLowerCase() === 'msedge.exe') {
    args.push(AUTOMATION_SWITCH)
  }
  // Playwright still uses classic --headless on Chromium/Edge. --headless=new
  // plus Edge's compat-layer relaunch drops inherited CDP pipe fds on Windows.
  if (headless) args.push(platform === 'win32' ? '--headless' : '--headless=new')
  if (!sandbox?.enabled) args.push('--no-sandbox')
  // Chrome 138+ disables SwiftShader WebGL fallback in GPU-less Linux
  // containers unless --enable-unsafe-swiftshader is passed, leaving WebGL
  // completely null (an immediate anti-bot red flag).
  if (platform === 'linux') {
    args.push('--enable-unsafe-swiftshader', '--use-gl=angle', '--use-angle=swiftshader')
  }
  if (platform === 'win32') {
    // Edge may relaunch through the compat layer and drop inherited stdio / CDP
    // pipe fds 3 and 4. Playwright ships the same switches for that reason.
    // Crashpad's helper uses Mojo named pipes with the Windows default DACL
    // (SYSTEM/Administrators only), which fails the restricted-token check and
    // aborts the browser; disable it and keep GPU in-process for the same reason.
    args.push(
      '--edge-skip-compat-layer-relaunch',
      '--do-not-de-elevate',
      '--disable-stack-profiler',
      '--disable-crash-reporter',
      '--disable-breakpad',
      '--in-process-gpu',
    )
  }
  if (proxy) args.push(`--proxy-server=${typeof proxy === 'string' ? proxy : proxy.server}`)
  for (const raw of extraArgs) {
    const arg = String(raw)
    if (arg === AUTOMATION_SWITCH || arg.startsWith(`${AUTOMATION_SWITCH}=`)) continue
    if (arg.startsWith('--remote-debugging-port=')) continue
    if (arg.startsWith('--user-data-dir=')) continue
    if (arg.startsWith('--lang=') || arg === '--lang') continue
    if (arg.startsWith('--accept-lang=') || arg === '--accept-lang') continue
    if (arg.startsWith('--window-size=')) continue
    if (arg === '--no-sandbox' && args.includes('--no-sandbox')) continue
    if (arg === AUTOMATION_CONTROLLED_FLAG) continue
    args.push(arg)
  }
  return withExtensionLaunchArgs(mergeDisableFeatures(args, disabledFeatures), extensions)
}

export function resolveLaunchEnvironment(config = {}, { executable = config.executable, chromeVersion, platform = process.platform, arch = process.arch, sandbox } = {}) {
  const locale = config.locale || DEFAULT_LOCALE
  const timezoneId = config.timezoneId || DEFAULT_TIMEZONE
  const languages = Array.isArray(config.languages) && config.languages.length ? [...config.languages] : languageListFor(locale)
  const headers = { ...(config.extraHTTPHeaders || {}) }
  if (!headers['Accept-Language'] && !headers['accept-language']) {
    headers['Accept-Language'] = acceptLanguageFor(locale)
  }
  const resolvedSandbox = sandbox || resolveChromeSandbox({ platform, env: config.env })
  const extraArgs = [...(config.args || [])]
  const args = desktopChromeLaunchArgs({
    executable, platform,
    locale,
    languages,
    headless: config.headless,
    sandbox: resolvedSandbox,
    proxy: config.proxy,
    extraArgs,
  })
  // A constructed UA is available for tests, but the live launcher leaves
  // official Chrome's own user agent and brands unless the caller overrides.
  const userAgent = config.userAgent || desktopChromeUserAgent(chromeVersion, { platform, arch })
  return {
    locale,
    languages,
    timezoneId,
    userAgent,
    extraHTTPHeaders: headers,
    args,
    sandbox: resolvedSandbox,
    applyUserAgent: Boolean(config.userAgent),
    initScript: environmentInitScript({ language: locale, languages }),
  }
}

export async function clearStaleChromeProfileLocks(profile, { readlink = fsReadlink, unlink = fsUnlink, pidExists } = {}) {
  if (!profile) return []
  const removed = []
  const alive = pidExists || ((pid) => {
    try { process.kill(pid, 0); return true } catch { return false }
  })
  for (const name of PROFILE_LOCK_FILES) {
    const file = path.join(profile, name)
    try {
      if (name === 'SingletonLock') {
        let target = ''
        try { target = await readlink(file) } catch { /* Regular file or missing. */ }
        const pid = Number(String(target).split('-').at(-1))
        if (Number.isInteger(pid) && pid > 0 && alive(pid)) continue
      }
      await unlink(file)
      removed.push(name)
    } catch (error) {
      if (error && error.code !== 'ENOENT') throw error
    }
  }
  return removed
}

export function parseDevToolsActivePort(text) {
  const [portLine] = String(text || '').trim().split('\n')
  const port = Number(portLine)
  if (!Number.isInteger(port) || port <= 0) return undefined
  return { port, cdpUrl: `http://127.0.0.1:${port}` }
}

export async function waitForDevToolsEndpoint(profile, {
  process: child,
  timeout = LAUNCH_TIMEOUT_MS,
  readFile = fsReadFile,
  sleep = delay,
  now = Date.now,
} = {}) {
  const deadline = now() + timeout
  const file = path.join(profile, 'DevToolsActivePort')
  let stderr = ''
  const collect = (chunk) => {
    stderr += String(chunk)
    if (stderr.length > 8000) stderr = stderr.slice(-8000)
  }
  child?.stderr?.on?.('data', collect)
  try {
    while (now() < deadline) {
      if (child && child.exitCode != null) {
        throw new Error(
          `Chrome exited before DevTools became ready (code ${child.exitCode}${
            child.signalCode ? `, signal ${child.signalCode}` : ''
          }). ${stderr.slice(-2000)}`.trim(),
        )
      }
      try {
        const parsed = parseDevToolsActivePort(await readFile(file, 'utf8'))
        if (parsed) return parsed
      } catch { /* The port file is not ready yet. */ }
      await sleep(50)
    }
    throw new Error(`Chrome did not publish a DevTools endpoint within ${timeout}ms. ${stderr.slice(-2000)}`.trim())
  } finally {
    child?.stderr?.off?.('data', collect)
  }
}

export function stopProcess(child, { timeout = 2000, killTimeout = 1000 } = {}) {
  return new Promise((resolve) => {
    if (!child || child.exitCode != null || child.killed) {
      resolve()
      return
    }
    let settled = false
    let termTimer
    let killTimer
    const finish = () => {
      if (settled) return
      settled = true
      clearTimeout(termTimer)
      clearTimeout(killTimer)
      resolve()
    }
    child.once('exit', finish)
    try { child.kill('SIGTERM') } catch { finish(); return }
    if (settled) return
    termTimer = setTimeout(() => {
      try { child.kill('SIGKILL') } catch { /* Already gone. */ }
    }, timeout)
    killTimer = setTimeout(finish, timeout + killTimeout)
  })
}

export async function startDesktopChromeProcess({
  executable,
  chromium,
  profile,
  headless = false,
  environment,
  proxy,
  extraArgs = [],
  env,
  extensionPath,
  timeout = LAUNCH_TIMEOUT_MS,
  spawn = defaultSpawn,
  clearLocks = clearStaleChromeProfileLocks,
  seedPreferences = seedProfilePreferences,
  waitForEndpoint = waitForDevToolsEndpoint,
} = {}) {
  if (!executable) throw new Error('No Chrome executable is configured for the harness browser.')
  if (!profile) throw new Error('A Chrome user-data-dir is required.')
  const sandbox = environment?.sandbox || resolveChromeSandbox()
  const stealthExtension = extensionPath === undefined
    ? await resolveStealthExtensionPath({ env: env || process.env })
    : extensionPath
  const args = desktopChromeLaunchArgs({
    executable,
    locale: environment?.locale,
    languages: environment?.languages,
    profile,
    remoteDebuggingPort: chromium ? null : 0,
    headless,
    sandbox,
    proxy: proxy || environment?.proxy,
    extraArgs,
    extensions: stealthExtension ? [stealthExtension] : [],
  })
  await clearLocks(profile)
  if (seedPreferences) await seedPreferences(profile)
  // A network-backed new-tab page can block CDP attachment before tabs can be restored.
  args.push('about:blank')
  if (chromium && env?.PULLA_CDP_PIPES === '1') {
    const connected = await connectInheritedChrome({ chromium, executable, args, env, spawn, timeout })
    return { ...connected, args, sandbox, executable, extension: stealthExtension }
  }
  if (chromium) {
    // The local worker controls Chrome over inherited pipes. No localhost listener
    // or Windows loopback exemption, and no third-party browser profile.
    const context = await chromium.launchPersistentContext(profile, {
      executablePath: executable, ignoreDefaultArgs: true, args, env, headless, timeout,
      viewport: null, acceptDownloads: true,
    })
    return { context, args, sandbox, executable, extension: stealthExtension }
  }
  // Strip proxy env for Windows AppContainer so Edge can publish DevTools before
  // any CONNECT to the account egress proxy.
  const childEnv = { ...(env || chromeProcessEnv(process.env, environment)) }
  if (process.platform === 'win32') {
    for (const key of Object.keys(childEnv)) {
      if (/^(https?_proxy|all_proxy|ftp_proxy)$/i.test(key)) delete childEnv[key]
    }
    childEnv.NO_PROXY = childEnv.NO_PROXY || '127.0.0.1,localhost,::1'
    childEnv.no_proxy = childEnv.NO_PROXY
  }
  const child = spawn(executable, args, {
    env: childEnv,
    // AppContainer workers deadlock if Edge stdio uses pipes here (CreatePipe /
    // inheritance stalls before the child runs). Wait for DevToolsActivePort only.
    stdio: process.platform === 'win32' ? ['ignore', 'ignore', 'ignore'] : ['ignore', 'ignore', 'pipe'],
    detached: false,
  })
  let endpoint
  try {
    const spawnError = new Promise((_, reject) => {
      child.once('error', (error) => {
        reject(new Error(`Chrome executable could not be started: ${error.message}`))
      })
    })
    endpoint = await Promise.race([
      waitForEndpoint(profile, { process: child, timeout }),
      spawnError,
    ])
  } catch (error) {
    await stopProcess(child)
    const sandboxNote = sandbox?.enabled
      ? 'Chrome sandbox was enabled.'
      : `Chrome is running with --no-sandbox (${sandbox?.reason || 'required'}).`
    error.message = `Failed to start desktop Chrome within ${timeout}ms: ${error.message} executable=${executable} ${sandboxNote}`
    throw error
  }
  return { process: child, ...endpoint, args, sandbox, executable, extension: stealthExtension }
}
