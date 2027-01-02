// The Windows account launcher supplies anonymous pipes. libuv's default
// stdio: 'pipe' would create named pipes and reopen them for WRITE_DAC.
import { closeSync, createReadStream, createWriteStream } from 'node:fs'

// Chromium's DevTools pipe protocol uses NUL-delimited UTF-8 JSON.
export function devToolsPipe(input, output) {
  let pending = ''
  let closed = false
  const transport = {
    send(message) {
      if (!closed) output.write(JSON.stringify(message) + '\0')
    },
    close(reason) {
      if (closed) return
      closed = true
      input.destroy()
      output.destroy()
      transport.onclose?.(reason)
    },
  }
  input.setEncoding('utf8')
  input.on('data', chunk => {
    const parts = chunk.split('\0')
    for (let i = 0; i < parts.length - 1; i++) {
      const packet = pending + parts[i]
      pending = ''
      let message
      try { message = JSON.parse(packet) }
      catch (error) { return transport.close(error.message) }
      transport.onmessage?.(message)
      if (closed) return
    }
    pending += parts.at(-1)
  })
  input.once('end', () => transport.close())
  for (const stream of [input, output]) stream.on('error', error => transport.close(error.message))
  return transport
}

export async function connectInheritedChrome({ chromium, executable, args, env, spawn, timeout }) {
  const transport = devToolsPipe(createReadStream(null, { fd: 5 }), createWriteStream(null, { fd: 6 }))
  let child
  try {
    // Chromium reads commands on fd 3 and writes events on fd 4. Never pass
    // the worker's own RPC stdin/stdout or an account's other pipe ends.
    child = spawn(executable, args, { env, stdio: [7, 7, 2, 3, 4], detached: false })
  } catch (error) {
    transport.close()
    throw error
  } finally {
    for (const fd of [3, 4, 7]) closeSync(fd)
  }
  const exited = new Promise((_, reject) => {
    child.once('error', reject)
    child.once('exit', (code, signal) => reject(new Error('Chromium exited during startup: ' + (code ?? signal))))
  })
  try {
    const browser = await Promise.race([chromium.connectOverCDP(transport, { timeout }), exited])
    return { context: browser.contexts()[0], process: child }
  } catch (error) {
    transport.close()
    if (child.pid && child.exitCode === null) child.kill()
    throw error
  }
}
