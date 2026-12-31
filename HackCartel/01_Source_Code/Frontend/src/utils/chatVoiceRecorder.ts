const TARGET_SAMPLE_RATE = 16_000;
const MAX_RECORDING_MS = 29_500; // Fits safely inside backend's 30s / 2 MiB WAV contract (~944 KB at 16 kHz mono)
const SILENCE_AUTO_STOP_MS = 2_000;
const NO_SPEECH_TIMEOUT_MS = 8_500;
const SPEECH_RMS_THRESHOLD = 0.02;
const WAVEFORM_BAR_COUNT = 18;
const ANALYSIS_INTERVAL_MS = 65;

export type AutoVoiceStopReason =
  | "manual"
  | "silence"
  | "max_duration"
  | "no_speech";

export type AutoVoiceResult = {
  wavBlob: Blob;
  durationSeconds: number;
  stopReason: AutoVoiceStopReason;
  hadSpeech: boolean;
};

export type AutoVoiceCallbacks = {
  onLevels: (levels: number[]) => void;
  onTick: (elapsedSeconds: number, speechDetected: boolean) => void;
  onComplete: (result: AutoVoiceResult) => void;
  onError: (message: string) => void;
};

function resampleToMono(decoded: AudioBuffer, targetRate: number): Float32Array {
  const sourceLength = decoded.length;
  const targetLength = Math.max(
    1,
    Math.ceil((sourceLength * targetRate) / decoded.sampleRate),
  );
  const target = new Float32Array(targetLength);

  for (let i = 0; i < targetLength; i += 1) {
    const pos = (i * decoded.sampleRate) / targetRate;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const nextIdx = Math.min(idx + 1, sourceLength - 1);

    let sum = 0;
    for (let ch = 0; ch < decoded.numberOfChannels; ch += 1) {
      const chData = decoded.getChannelData(ch);
      sum += chData[idx] * (1 - frac) + chData[nextIdx] * frac;
    }
    target[i] = sum / decoded.numberOfChannels;
  }

  return target;
}

function encodePcmWav(samples: Float32Array, sampleRate: number): Blob {
  const bytesPerSample = 2;
  const buffer = new ArrayBuffer(44 + samples.length * bytesPerSample);
  const view = new DataView(buffer);

  const writeString = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i += 1) {
      view.setUint8(offset + i, value.charCodeAt(i));
    }
  };

  writeString(0, "RIFF");
  view.setUint32(4, 36 + samples.length * bytesPerSample, true);
  writeString(8, "WAVE");
  writeString(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * bytesPerSample, true);
  view.setUint16(32, bytesPerSample, true);
  view.setUint16(34, 16, true);
  writeString(36, "data");
  view.setUint32(40, samples.length * bytesPerSample, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i += 1) {
    const sample = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(
      offset,
      sample < 0 ? sample * 0x8000 : sample * 0x7fff,
      true,
    );
    offset += bytesPerSample;
  }

  return new Blob([buffer], { type: "audio/wav" });
}

async function convertBlobTo16kWav(blob: Blob): Promise<{ wavBlob: Blob; durationSeconds: number }> {
  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) {
    throw new Error("Audio processing is not supported in this browser.");
  }

  const ctx = new AudioCtx();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const clampedDuration = Math.min(decoded.duration, 29.9);
    const monoSamples = resampleToMono(decoded, TARGET_SAMPLE_RATE);
    const maxSamples = Math.floor(29.9 * TARGET_SAMPLE_RATE);
    const clippedSamples =
      monoSamples.length > maxSamples ? monoSamples.subarray(0, maxSamples) : monoSamples;
    return {
      wavBlob: encodePcmWav(clippedSamples, TARGET_SAMPLE_RATE),
      durationSeconds: clampedDuration,
    };
  } finally {
    await ctx.close();
  }
}

export class ChatAutoVoiceRecorder {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private audioContext: AudioContext | null = null;
  private analysisTimer: number | null = null;
  private chunks: Blob[] = [];
  private stopReason: AutoVoiceStopReason = "manual";
  private hadSpeech = false;
  private stopped = false;

  async start(callbacks: AutoVoiceCallbacks): Promise<void> {
    if (!window.MediaRecorder || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Voice recording is not supported by this browser.");
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    this.stream = stream;
    this.chunks = [];
    this.stopReason = "manual";
    this.hadSpeech = false;
    this.stopped = false;

    const preferredTypes = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
    ];
    const mimeType =
      typeof MediaRecorder.isTypeSupported === "function"
        ? preferredTypes.find((type) => MediaRecorder.isTypeSupported(type))
        : undefined;

    const recorder = mimeType
      ? new MediaRecorder(stream, { mimeType })
      : new MediaRecorder(stream);
    this.recorder = recorder;

    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) {
        this.chunks.push(event.data);
      }
    };

    recorder.onstop = () => {
      const reason = this.stopReason;
      const spoke = this.hadSpeech;
      const recordedChunks = this.chunks.slice();
      const recMime = recorder.mimeType || "audio/webm";
      this.cleanupHardware();

      if (reason === "no_speech" || recordedChunks.length === 0) {
        callbacks.onComplete({
          wavBlob: new Blob([], { type: "audio/wav" }),
          durationSeconds: 0,
          stopReason: "no_speech",
          hadSpeech: false,
        });
        return;
      }

      const rawBlob = new Blob(recordedChunks, { type: recMime });
      void convertBlobTo16kWav(rawBlob)
        .then(({ wavBlob, durationSeconds }) => {
          callbacks.onComplete({
            wavBlob,
            durationSeconds,
            stopReason: reason,
            hadSpeech: spoke,
          });
        })
        .catch(() => {
          callbacks.onError("Could not process your recorded audio. Please try again.");
        });
    };

    // Set up Web Audio AnalyserNode for live waveform pattern + silence auto-stop.
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;

    const startedAt = Date.now();
    let lastSpeechAt = startedAt;
    const barHistory = new Array<number>(WAVEFORM_BAR_COUNT).fill(0.14);

    if (AudioCtx) {
      const audioContext = new AudioCtx();
      this.audioContext = audioContext;
      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.65;
      source.connect(analyser);

      const timeData = new Float32Array(analyser.fftSize);
      const freqData = new Uint8Array(analyser.frequencyBinCount);

      this.analysisTimer = window.setInterval(() => {
        if (this.stopped) return;
        const now = Date.now();
        const elapsedMs = now - startedAt;

        analyser.getFloatTimeDomainData(timeData);
        let sumSq = 0;
        for (let i = 0; i < timeData.length; i += 1) {
          sumSq += timeData[i] * timeData[i];
        }
        const rms = Math.sqrt(sumSq / timeData.length);

        if (rms >= SPEECH_RMS_THRESHOLD) {
          this.hadSpeech = true;
          lastSpeechAt = now;
        }

        // Build animated waveform bars from frequency bins + recent energy.
        analyser.getByteFrequencyData(freqData);
        const usableBins = Math.min(freqData.length, 48);
        const step = Math.max(1, Math.floor(usableBins / WAVEFORM_BAR_COUNT));
        const nextBars: number[] = [];
        for (let b = 0; b < WAVEFORM_BAR_COUNT; b += 1) {
          const raw = freqData[Math.min(b * step + 1, freqData.length - 1)] / 255;
          const boosted = Math.min(1, Math.max(0.14, raw * 1.45 + rms * 2.2));
          nextBars.push(Number((barHistory[b] * 0.35 + boosted * 0.65).toFixed(2)));
        }
        for (let b = 0; b < WAVEFORM_BAR_COUNT; b += 1) {
          barHistory[b] = nextBars[b];
        }

        callbacks.onLevels(nextBars);
        callbacks.onTick(Math.min(30, Math.floor(elapsedMs / 1000)), this.hadSpeech);

        if (elapsedMs >= MAX_RECORDING_MS) {
          this.stop("max_duration");
        } else if (this.hadSpeech && now - lastSpeechAt >= SILENCE_AUTO_STOP_MS) {
          this.stop("silence");
        } else if (!this.hadSpeech && elapsedMs >= NO_SPEECH_TIMEOUT_MS) {
          this.stop("no_speech");
        }
      }, ANALYSIS_INTERVAL_MS);
    } else {
      // Fallback timer without AnalyserNode.
      this.analysisTimer = window.setInterval(() => {
        if (this.stopped) return;
        const elapsedMs = Date.now() - startedAt;
        this.hadSpeech = true;
        callbacks.onTick(Math.min(30, Math.floor(elapsedMs / 1000)), true);
        if (elapsedMs >= MAX_RECORDING_MS) {
          this.stop("max_duration");
        }
      }, 250);
    }

    recorder.start(250);
  }

  stop(reason: AutoVoiceStopReason = "manual"): void {
    if (this.stopped) return;
    this.stopped = true;
    this.stopReason = reason;

    if (this.analysisTimer !== null) {
      window.clearInterval(this.analysisTimer);
      this.analysisTimer = null;
    }

    if (this.recorder && this.recorder.state !== "inactive") {
      try {
        this.recorder.stop();
      } catch {
        this.cleanupHardware();
      }
    } else {
      this.cleanupHardware();
    }
  }

  cancel(): void {
    this.stopped = true;
    if (this.recorder) {
      this.recorder.onstop = null;
      if (this.recorder.state !== "inactive") {
        try {
          this.recorder.stop();
        } catch {
          // Ignore recorder stop errors on teardown.
        }
      }
    }
    this.cleanupHardware();
  }

  private cleanupHardware(): void {
    if (this.analysisTimer !== null) {
      window.clearInterval(this.analysisTimer);
      this.analysisTimer = null;
    }
    if (this.audioContext) {
      void this.audioContext.close().catch(() => undefined);
      this.audioContext = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((track) => track.stop());
      this.stream = null;
    }
    this.recorder = null;
  }
}

export const CHAT_VOICE_MAX_SECONDS = 30;
