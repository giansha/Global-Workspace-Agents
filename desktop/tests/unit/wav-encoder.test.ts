import { describe, expect, it } from "vitest";
import { downsampleFloat32, encodeMonoWav16k } from "../../src/renderer/audio-recorder";

describe("wav-encoder", () => {
  it("downsamples 48kHz PCM cleanly to 16kHz", () => {
    const input = new Float32Array(4800);
    for (let i = 0; i < input.length; i++) {
      input[i] = Math.sin((2 * Math.PI * 440 * i) / 48000);
    }
    const out = downsampleFloat32(input, 48000, 16000);
    expect(out.length).toBe(1600);
    expect(Math.max(...Array.from(out).map(Math.abs))).toBeLessThanOrEqual(1.0);
  });

  it("encodes a valid RIFF/WAVE 16kHz mono 16-bit PCM header and payload", () => {
    const samples = new Float32Array([0, 0.5, -0.5, 1.0, -1.0]);
    const buf = encodeMonoWav16k(samples, 16000);
    expect(buf.byteLength).toBe(44 + samples.length * 2);

    const view = new DataView(buf);
    const ascii = (offset: number, len: number) =>
      String.fromCharCode(...new Uint8Array(buf, offset, len));

    expect(ascii(0, 4)).toBe("RIFF");
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2);
    expect(ascii(8, 4)).toBe("WAVE");
    expect(ascii(12, 4)).toBe("fmt ");
    expect(view.getUint32(16, true)).toBe(16); // PCM chunk size
    expect(view.getUint16(20, true)).toBe(1); // PCM format
    expect(view.getUint16(22, true)).toBe(1); // mono
    expect(view.getUint32(24, true)).toBe(16000); // sample rate
    expect(view.getUint32(28, true)).toBe(32000); // byte rate
    expect(view.getUint16(32, true)).toBe(2); // block align
    expect(view.getUint16(34, true)).toBe(16); // bits per sample
    expect(ascii(36, 4)).toBe("data");
    expect(view.getUint32(40, true)).toBe(samples.length * 2);

    expect(view.getInt16(44, true)).toBe(0);
    expect(view.getInt16(46, true)).toBeGreaterThan(16000);
    expect(view.getInt16(48, true)).toBeLessThan(-16000);
    expect(view.getInt16(50, true)).toBe(32767);
    expect(view.getInt16(52, true)).toBe(-32768);
  });
});
