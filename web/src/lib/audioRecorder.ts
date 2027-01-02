/**
 * Pure Web Audio API 16kHz Mono 16-bit PCM WAV recorder.
 * Zero ffmpeg dependency and 100% compatible with Chrome, Safari, and macOS WKWebView.
 */

export interface VoiceMeterSample {
  level: number; // 0..1 normalized RMS amplitude
  durationSec: number;
}

export interface RecordedWavAudio {
  blob: Blob;
  durationSec: number;
  sampleRate: number;
}

const TARGET_SAMPLE_RATE = 16000;

function downsampleBuffer(
  chunks: Float32Array[],
  totalLength: number,
  inputRate: number,
  targetRate: number,
): Float32Array {
  const merged = new Float32Array(totalLength);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.length;
  }

  if (inputRate === targetRate) {
    return merged;
  }

  const ratio = inputRate / targetRate;
  const newLength = Math.max(1, Math.round(merged.length / ratio));
  const result = new Float32Array(newLength);

  for (let i = 0; i < newLength; i += 1) {
    const pos = i * ratio;
    const left = Math.floor(pos);
    const right = Math.min(left + 1, merged.length - 1);
    const frac = pos - left;
    result[i] = merged[left] * (1 - frac) + merged[right] * frac;
  }
  return result;
}

function encodeWav16BitMono(samples: Float32Array, sampleRate: number): Blob {
  const dataBytes = samples.length * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);

  const writeString = (off: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(off + i, str.charCodeAt(i));
    }
  };

  writeString(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeString(8, 'WAVE');
  writeString(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // ByteRate = sampleRate * channels * bytesPerSample
  view.setUint16(32, 2, true); // BlockAlign
  view.setUint16(34, 16, true); // BitsPerSample
  writeString(36, 'data');
  view.setUint32(40, dataBytes, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

export class WavVoiceRecorder {
  private stream: MediaStream | null = null;
  private audioCtx: AudioContext | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private processorNode: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private chunks: Float32Array[] = [];
  private totalSamples = 0;
  private startedAt = 0;
  private inputSampleRate = 48000;
  private active = false;

  async start(onMeter?: (sample: VoiceMeterSample) => void): Promise<void> {
    if (this.active) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('Microphone capture is unavailable in this browser/context.');
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      },
    });

    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) {
      stream.getTracks().forEach((t) => t.stop());
      throw new Error('Web Audio API is not supported.');
    }

    const audioCtx = new AudioCtx();
    if (audioCtx.state === 'suspended') {
      await audioCtx.resume();
    }

    const source = audioCtx.createMediaStreamSource(stream);
    const processor = audioCtx.createScriptProcessor(4096, 1, 1);
    const gain = audioCtx.createGain();
    gain.gain.value = 0; // keep graph active without echoing mic to speakers

    this.stream = stream;
    this.audioCtx = audioCtx;
    this.sourceNode = source;
    this.processorNode = processor;
    this.silentGain = gain;
    this.chunks = [];
    this.totalSamples = 0;
    this.inputSampleRate = audioCtx.sampleRate || 48000;
    this.startedAt = performance.now();
    this.active = true;

    processor.onaudioprocess = (ev) => {
      if (!this.active) return;
      const input = ev.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);
      this.chunks.push(copy);
      this.totalSamples += copy.length;

      if (onMeter) {
        let sumSq = 0;
        for (let i = 0; i < copy.length; i += 4) {
          sumSq += copy[i] * copy[i];
        }
        const rms = Math.sqrt(sumSq / Math.max(1, copy.length / 4));
        const level = Math.min(1, rms * 6.5);
        const durationSec = (performance.now() - this.startedAt) / 1000;
        onMeter({ level, durationSec });
      }
    };

    source.connect(processor);
    processor.connect(gain);
    gain.connect(audioCtx.destination);
  }

  private teardown(): void {
    this.active = false;
    try {
      this.processorNode?.disconnect();
      this.sourceNode?.disconnect();
      this.silentGain?.disconnect();
    } catch {
      // ignore disconnect errors
    }
    this.processorNode = null;
    this.sourceNode = null;
    this.silentGain = null;

    if (this.stream) {
      this.stream.getTracks().forEach((t) => t.stop());
      this.stream = null;
    }
    if (this.audioCtx) {
      void this.audioCtx.close().catch(() => {});
      this.audioCtx = null;
    }
  }

  async stop(): Promise<RecordedWavAudio> {
    const durationSec = this.startedAt ? (performance.now() - this.startedAt) / 1000 : 0;
    const chunks = this.chunks;
    const total = this.totalSamples;
    const inRate = this.inputSampleRate;

    this.teardown();
    this.chunks = [];
    this.totalSamples = 0;

    if (total === 0) {
      throw new Error('No audio samples captured. Please check microphone input.');
    }

    const downsampled = downsampleBuffer(chunks, total, inRate, TARGET_SAMPLE_RATE);
    const blob = encodeWav16BitMono(downsampled, TARGET_SAMPLE_RATE);
    return {
      blob,
      durationSec,
      sampleRate: TARGET_SAMPLE_RATE,
    };
  }

  cancel(): void {
    this.teardown();
    this.chunks = [];
    this.totalSamples = 0;
  }
}
