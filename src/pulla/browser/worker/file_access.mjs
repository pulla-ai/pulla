// Browser-authored filesystem and Playwright operations share the account scope.
// Runtime-owned browser profiles remain outside the work-file interface.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export function fileAccess(runtime) {
  function resolve(value) {
    let target = value instanceof URL ? fileURLToPath(value) : String(value)
    const aliases = runtime.filePolicy?.aliases || {}
    const mount = Object.keys(aliases).find(p => target === p || target.startsWith(p + '/'))
    if (mount) target = path.join(aliases[mount], target.slice(mount.length))
    if (process.platform === 'win32' && (/^[\\/]{2}/.test(target) || target.slice(2).includes(':'))) {
      throw new Error('请使用账号内的本地文件路径')
    }
    target = path.resolve(runtime.workspace, target)
    // Resolve through the handle on Windows. Walking from the drive root with
    // lstat would need permissions on directories outside the account.
    const suffix = []
    for (;;) {
      try {
        return path.join(fs.realpathSync.native(target), ...suffix)
      } catch (error) {
        const parent = path.dirname(target)
        if (error.code !== 'ENOENT' || parent === target) throw error
        // A new file may have missing parents. A dangling link is an existing
        // object and must never be treated as a new path inside the account.
        if (fs.lstatSync(target, { throwIfNoEntry: false })) throw error
        suffix.unshift(path.basename(target))
        target = parent
      }
    }
  }
  function check(value, mode = 'read') {
    if (typeof value !== 'string' && !(value instanceof URL)) throw new Error('文件操作需要明确路径；编程任务请使用 Bash')
    const target = resolve(value)
    if (target === '/var/lib/pulla-runtime' || target.startsWith('/var/lib/pulla-runtime/') || target.startsWith('/pulla/.runtime')) throw new Error('运行状态由系统管理，请使用工作文件')
    const policy = runtime.filePolicy || { read: [], write: [runtime.workspace] }
    const scopes = [...(policy.write || []), ...(mode === 'read' ? policy.read || [] : [])]
    if (!scopes.some(scope => {
      const relative = path.relative(scope, target)
      return !path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep)
    })) {
      throw new Error('只能访问本人账号的工作文件')
    }
    return target
  }
  const reads = new Set(['readFile','readdir','stat','lstat','realpath','access','readlink','exists','createReadStream'])
  const writes = new Set(['writeFile','appendFile','mkdir','rmdir','rm','unlink','truncate','chmod','chown','utimes','createWriteStream'])
  function scopedFs(source) {
    return new Proxy({}, { get(_, method) {
      if (method === 'promises') return scopedFs(fs.promises)
      if (method === 'constants') return fs.constants
      const base = String(method).replace(/Sync$/, '')
      if (typeof source[method] !== 'function' || !reads.has(base) && !writes.has(base) && !['copyFile','rename'].includes(base)) {
        throw new Error(`浏览器代码不提供 fs.${String(method)}；请用 Bash 处理文件或子进程`)
      }
      return (...args) => {
        args[0] = check(args[0], writes.has(base) || base === 'rename' ? 'write' : 'read')
        if (['copyFile','rename'].includes(base)) args[1] = check(args[1], 'write')
        const call = source[method]
        if (base === 'realpath' && call.native) return call.native(...args)
        return call(...args)
      }
    } })
  }
  const cache = new WeakMap()
  const kind = value => (value?.constructor?.name || '').replace(/^_+/, '')
  const objects = new Set(['Page','BrowserContext','Browser','Locator','Frame','ElementHandle','JSHandle','FileChooser','Download','APIRequestContext','Route'])
  function wrap(value, force = false) {
    if (value?.then && typeof value.then === 'function') return value.then(v => wrap(v))
    if (Array.isArray(value)) return value.map(v => wrap(v))
    if (!value || typeof value !== 'object' || !force && !objects.has(kind(value))) return value
    if (cache.has(value)) return cache.get(value)
    const proxy = new Proxy(value, { get(target, key) {
      const fn = Reflect.get(target, key)
      if (typeof fn !== 'function') return fn
      return (...args) => {
        if (['newCDPSession','newBrowserCDPSession'].includes(String(key))) throw new Error('请使用 Browser 工具或标准页面方法')
        if (['setInputFiles','setFiles'].includes(String(key))) {
          const index = key === 'setInputFiles' && ['Page','Frame'].includes(kind(target)) ? 1 : 0
          const list = Array.isArray(args[index]) ? args[index] : [args[index]]
          args[index] = list.map(item => typeof item === 'string' ? check(item) : item)
        }
        if (['screenshot','pdf','storageState','fulfill'].includes(String(key)) && args[0]?.path) {
          args[0] = { ...args[0], path: check(args[0].path, key === 'fulfill' ? 'read' : 'write') }
        }
        if (key === 'saveAs') args[0] = check(args[0], 'write')
        if (['goto','open'].includes(String(key)) && String(args[0]).startsWith('file:')) check(fileURLToPath(args[0]))
        if (['on','once'].includes(String(key)) && typeof args[1] === 'function') {
          const callback = args[1]; args[1] = (...items) => callback(...items.map(v => wrap(v)))
        }
        if (['evaluate', 'evaluateHandle'].includes(String(key)) && ['Page', 'Frame', 'Locator'].includes(kind(target)) && runtime.evaluatePage) {
          return wrap(runtime.evaluatePage(target, key, args))
        }
        return wrap(fn.apply(target, args))
      }
    } })
    cache.set(value, proxy)
    return proxy
  }
  return { check, fs: scopedFs(fs), wrap }
}
