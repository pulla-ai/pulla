import { randomUUID } from 'node:crypto'

// One live surface per account. Keep only the latest JPEG. Slow viewers
// skip intermediate frames, and a static page sends just a status heartbeat.
export class PreviewStream {
  async read(cdp, { width, height }, quality, after) {
    let stream = this.current
    if (!stream || stream.cdp !== cdp || stream.width !== width || stream.height !== height || stream.quality !== quality) {
      this.stop()
      stream = this.current = { cdp, width, height, quality, readers: new Set() }
      stream.onFrame = ({ data, sessionId }) => {
        void cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {})
        stream.frame = { frame_id: randomUUID(), data }
        for (const wake of stream.readers) wake()
      }
      cdp.on('Page.screencastFrame', stream.onFrame)
      void cdp.send('Page.startScreencast', {
        format: 'jpeg', quality, maxWidth: width, maxHeight: height,
      }).catch(() => { if (stream === this.current) this.stop() })
    }
    clearTimeout(stream.idle)
    stream.idle = setTimeout(() => this.stop(), 2500)
    stream.idle.unref()
    if (!stream.frame || stream.frame.frame_id === after) {
      await new Promise(resolve => {
        const wake = () => {
          clearTimeout(timer)
          stream.readers.delete(wake)
          resolve()
        }
        const timer = setTimeout(wake, 600)
        stream.readers.add(wake)
      })
    }
    if (stream !== this.current || !stream.frame) return null
    return stream.frame.frame_id === after ? { frame_id: after } : stream.frame
  }

  stop() {
    const stream = this.current
    if (!stream) return
    this.current = undefined
    clearTimeout(stream.idle)
    stream.cdp.off('Page.screencastFrame', stream.onFrame)
    void stream.cdp.send('Page.stopScreencast').catch(() => {})
    for (const wake of stream.readers) wake()
  }
}
