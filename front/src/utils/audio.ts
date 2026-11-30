/**
 * 浏览器录音 → WAV。
 *
 * 为什么不用 MediaRecorder
 * ------------------------
 * `MediaRecorder` 默认吐 `webm/opus`，体积小，但服务端是否解码 opus 未验证，
 * 而本机没有 ffmpeg 兜底转码。WAV 是实测可用的格式：
 * 16kHz / 16bit / 单声道，60 秒约 1.9MB，短语音完全可以接受。
 *
 * 为什么用 ScriptProcessorNode
 * ----------------------------
 * AudioWorklet 更现代，但要额外加载一个 worklet 模块文件；这里只做「攒 PCM、
 * 结束时编码」，ScriptProcessor 足够且零额外资源。它已标记废弃但各浏览器仍支持。
 */

export interface Recording {
  /** 停止并返回 WAV。 */
  stop: () => Promise<Blob>
  /** 丢弃这次录音（不出结果、不发请求）。 */
  cancel: () => void
}

function mergeChunks(chunks: Float32Array[]): Float32Array {
  const total = chunks.reduce((n, c) => n + c.length, 0)
  const out = new Float32Array(total)
  let offset = 0
  for (const chunk of chunks) {
    out.set(chunk, offset)
    offset += chunk.length
  }
  return out
}

/** 线性平均降采样。浏览器常把 AudioContext 强制到 48kHz，这里压回 16kHz 省体积。 */
function downsample(input: Float32Array, from: number, to: number): Float32Array {
  if (to >= from) return input
  const ratio = from / to
  const out = new Float32Array(Math.floor(input.length / ratio))
  for (let i = 0; i < out.length; i += 1) {
    const start = Math.floor(i * ratio)
    const end = Math.min(input.length, Math.floor((i + 1) * ratio))
    let sum = 0
    for (let j = start; j < end; j += 1) sum += input[j]
    out[i] = sum / Math.max(1, end - start)
  }
  return out
}

function encodeWav(samples: Float32Array, sampleRate: number): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2)
  const view = new DataView(buffer)
  const writeStr = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i))
  }

  writeStr(0, 'RIFF')
  view.setUint32(4, 36 + samples.length * 2, true)
  writeStr(8, 'WAVE')
  writeStr(12, 'fmt ')
  view.setUint32(16, 16, true) // PCM 头长度
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // 单声道
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true) // 字节率
  view.setUint16(32, 2, true) // 块对齐
  view.setUint16(34, 16, true) // 位深
  writeStr(36, 'data')
  view.setUint32(40, samples.length * 2, true)

  let offset = 44
  for (let i = 0; i < samples.length; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]))
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true)
    offset += 2
  }

  return new Blob([buffer], { type: 'audio/wav' })
}

export async function startRecording(targetRate = 16000): Promise<Recording> {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
  })

  const ctx = new AudioContext()
  const source = ctx.createMediaStreamSource(stream)
  const processor = ctx.createScriptProcessor(4096, 1, 1)
  const chunks: Float32Array[] = []

  processor.onaudioprocess = (event) => {
    // 必须复制：inputBuffer 的底层数组会被复用
    chunks.push(new Float32Array(event.inputBuffer.getChannelData(0)))
  }

  // ScriptProcessor 只有连到 destination 才会被驱动；
  // 串一个 0 增益的 GainNode，避免把麦克风声音外放成回声。
  const mute = ctx.createGain()
  mute.gain.value = 0
  source.connect(processor)
  processor.connect(mute)
  mute.connect(ctx.destination)

  let closed = false
  const teardown = () => {
    if (closed) return
    closed = true
    processor.onaudioprocess = null
    try { processor.disconnect() } catch { /* ignore */ }
    try { source.disconnect() } catch { /* ignore */ }
    try { mute.disconnect() } catch { /* ignore */ }
    stream.getTracks().forEach((track) => track.stop())
    void ctx.close()
  }

  return {
    stop: async () => {
      const sourceRate = ctx.sampleRate
      teardown()
      const merged = mergeChunks(chunks)
      return encodeWav(downsample(merged, sourceRate, targetRate), targetRate)
    },
    cancel: teardown,
  }
}
