const TARGET_SAMPLE_RATE = 16000;

export function downsampleFloat32(
  samples: Float32Array,
  srcRate: number,
  targetRate: number = TARGET_SAMPLE_RATE,
): Float32Array {
  if (srcRate <= 0 || samples.length === 0 || srcRate === targetRate) {
    return samples;
  }
  const ratio = srcRate / targetRate;
  const outLength = Math.max(1, Math.round(samples.length / ratio));
  const out = new Float32Array(outLength);
  for (let i = 0; i < outLength; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(samples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
    let sum = 0;
    for (let j = start; j < end; j++) {
      sum += samples[j];
    }
    out[i] = sum / (end - start);
  }
  return out;
}

export function encodeMonoWav16k(
  samples: Float32Array,
  sampleRate: number = TARGET_SAMPLE_RATE,
): ArrayBuffer {
  const numSamples = samples.length;
  const dataSize = numSamples * 2;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) {
      view.setUint8(offset + i, text.charCodeAt(i));
    }
  };

  writeAscii(0, "RIFF");
  view.setUint32(4, 36 + dataSize, true);
  writeAscii(8, "WAVE");
  writeAscii(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk length
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // byteRate = sampleRate * channels * bytesPerSample
  view.setUint16(32, 2, true); // blockAlign
  view.setUint16(34, 16, true); // bitsPerSample
  writeAscii(36, "data");
  view.setUint32(40, dataSize, true);

  let offset = 44;
  for (let i = 0; i < numSamples; i++) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    const int16 = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    view.setInt16(offset, int16, true);
    offset += 2;
  }

  return buffer;
}

declare global {
  interface Window {
    __GWA_TEST_PCM__?: { samples: number[]; sampleRate: number };
  }
}

export class WavMicrophoneRecorder {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private chunks: Float32Array[] = [];
  private sampleRate = 48000;
  private recording = false;
  private testPcm: { samples: Float32Array; sampleRate: number } | null = null;

  isRecording(): boolean {
    return this.recording;
  }

  async start(): Promise<void> {
    if (this.recording) return;
    this.chunks = [];
    this.testPcm = null;

    // Deterministic E2E hook when running in headless Xvfb without hardware mic
    if (typeof window !== "undefined" && window.__GWA_TEST_PCM__) {
      this.testPcm = {
        samples: new Float32Array(window.__GWA_TEST_PCM__.samples),
        sampleRate: window.__GWA_TEST_PCM__.sampleRate || TARGET_SAMPLE_RATE,
      };
      this.recording = true;
      return;
    }

    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("Microphone capture is unavailable in this environment.");
    }

    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    this.ctx = new AudioCtx();
    this.sampleRate = this.ctx.sampleRate;
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.processor = this.ctx.createScriptProcessor(4096, 1, 1);
    this.processor.onaudioprocess = (ev) => {
      if (!this.recording) return;
      const channel = ev.inputBuffer.getChannelData(0);
      this.chunks.push(new Float32Array(channel));
    };
    this.source.connect(this.processor);
    this.processor.connect(this.ctx.destination);
    this.recording = true;
  }

  async stop(): Promise<Blob> {
    if (!this.recording) {
      throw new Error("Recorder is not active.");
    }
    this.recording = false;

    if (this.testPcm) {
      const ds = downsampleFloat32(this.testPcm.samples, this.testPcm.sampleRate, TARGET_SAMPLE_RATE);
      const wav = encodeMonoWav16k(ds, TARGET_SAMPLE_RATE);
      this.testPcm = null;
      return new Blob([wav], { type: "audio/wav" });
    }

    const totalLen = this.chunks.reduce((acc, c) => acc + c.length, 0);
    const merged = new Float32Array(totalLen);
    let pos = 0;
    for (const chunk of this.chunks) {
      merged.set(chunk, pos);
      pos += chunk.length;
    }
    const rate = this.sampleRate;
    this.cleanup();

    const downsampled = downsampleFloat32(merged, rate, TARGET_SAMPLE_RATE);
    const wav = encodeMonoWav16k(downsampled, TARGET_SAMPLE_RATE);
    return new Blob([wav], { type: "audio/wav" });
  }

  cancel(): void {
    this.recording = false;
    this.testPcm = null;
    this.chunks = [];
    this.cleanup();
  }

  private cleanup(): void {
    try {
      this.processor?.disconnect();
      this.source?.disconnect();
      this.stream?.getTracks().forEach((t) => t.stop());
      void this.ctx?.close();
    } catch {
      // Ignore audio teardown errors
    }
    this.processor = null;
    this.source = null;
    this.stream = null;
    this.ctx = null;
    this.chunks = [];
  }
}
