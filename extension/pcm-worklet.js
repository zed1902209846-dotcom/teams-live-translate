// 运行在 AudioWorkletGlobalScope：把 16kHz 单声道 Float32 音频切成 100ms 一块的 Int16 PCM。
class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.pending = new Float32Array(0);
    this.chunkSamples = 1600; // 100ms @ 16000Hz
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || input.length === 0) return true;
    const channels = [];
    for (let c = 0; c < input.length; c++) {
      if (input[c] && input[c].length) channels.push(input[c]);
    }
    if (channels.length === 0) return true;

    // 多声道时取平均，避免只拿到左声道导致音量或人声缺失
    const len = channels[0].length;
    const channel = new Float32Array(len);
    if (channels.length === 1) {
      channel.set(channels[0]);
    } else {
      for (const ch of channels) {
        for (let i = 0; i < len; i++) channel[i] += ch[i];
      }
      const inv = 1 / channels.length;
      for (let i = 0; i < len; i++) channel[i] *= inv;
    }

    const merged = new Float32Array(this.pending.length + channel.length);
    merged.set(this.pending, 0);
    merged.set(channel, this.pending.length);

    const out = [];
    let offset = 0;
    while (merged.length - offset >= this.chunkSamples) {
      const pcm = new Int16Array(this.chunkSamples);
      for (let i = 0; i < this.chunkSamples; i++) {
        let s = merged[offset + i];
        if (s > 1) s = 1;
        else if (s < -1) s = -1;
        pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      out.push(pcm.buffer);
      offset += this.chunkSamples;
    }
    this.pending = merged.slice(offset);

    for (const buffer of out) {
      this.port.postMessage(buffer, [buffer]);
    }
    return true;
  }
}

registerProcessor('pcm-capture', PcmCaptureProcessor);
