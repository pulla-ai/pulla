// Reuse V8's inspector REPL mode: persistent bindings, top-level await and
// structured exceptions. No source rewriting and no terminal REPL error sink.
import { Session } from 'node:inspector/promises'
import vm from 'node:vm'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileAccess } from './file_access.mjs'

export class BrowserKernel {
  async initialize(runtime, print) {
    this.inspector = new Session()
    this.inspector.connect()
    this.inspector.on('Runtime.executionContextCreated', ({ params }) => {
      if (params.context.name === 'pulla-browser') this.contextId = params.context.id
    })
    await this.inspector.post('Runtime.enable')
    const require = createRequire(path.join(runtime.workspace, 'package.json'))
    this.files = fileAccess(runtime)
    const safeRequire = (name) => {
      name = name.replace(/^node:/, '')
      if (name === 'fs') return this.files.fs
      if (name === 'fs/promises') return this.files.fs.promises
      if (!['path','url','buffer','util','assert','crypto','querystring','events'].includes(name)) throw new Error('浏览器代码只提供页面操作与获批文件读写；其他依赖或子进程请用 Bash')
      return require(name)
    }
    this.context = vm.createContext({
      browser: this.files.wrap(runtime.facade(), true), workspace: runtime.workspace,
      console: { log: print, error: print, warn: print, info: print },
      require: safeRequire, importModule: async (name) => safeRequire(name),
      Buffer, URL, URLSearchParams, fetch,
      process: Object.freeze({ cwd: () => runtime.workspace, platform: process.platform, versions: Object.freeze({ ...process.versions }) }),
      setTimeout, clearTimeout, setInterval, clearInterval,
    }, { name: 'pulla-browser' })
  }
  async evaluate(code) {
    try {
      const result = await this.inspector.post('Runtime.evaluate', {
        expression: code, contextId: this.contextId, awaitPromise: true,
        replMode: true, objectGroup: 'browser-result',
      })
      if (result.exceptionDetails) {
        throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text)
      }
      const value = result.result
      if (!value.objectId) return value.value ?? value.unserializableValue
      const serialized = await this.inspector.post('Runtime.callFunctionOn', {
        objectId: value.objectId,
        functionDeclaration: 'function() { try { return JSON.parse(JSON.stringify(this)) } catch { return String(this) } }',
        returnByValue: true,
      })
      return serialized.result.value ?? value.description
    } finally {
      await this.inspector.post('Runtime.releaseObjectGroup', { objectGroup: 'browser-result' })
    }
  }
  close() { this.inspector?.disconnect() }
}
