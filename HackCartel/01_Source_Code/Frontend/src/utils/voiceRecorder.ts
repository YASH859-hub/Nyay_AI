const WAV_SAMPLE_RATE = 16000;
const MAX_RECORDING_MS = 30_000;
const MAX_RECORDING_SECONDS = 30;
const PERMISSION_TIMEOUT_MS = 8_000;

async function requestMicrophone(): Promise<MediaStream> {
  let timer: number | null = null;
  const streamPromise = navigator.mediaDevices.getUserMedia({
    audio: {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
    },
  });
  try {
    const timeoutPromise = new Promise<MediaStream>((_, reject) => {
      timer = window.setTimeout(
        () => reject(new Error("MICROPHONE_PERMISSION_TIMEOUT")),
        PERMISSION_TIMEOUT_MS,
      );
    });
    return await Promise.race([streamPromise, timeoutPromise]);
  } catch (error) {
    if (
      error instanceof Error &&
      error.message === "MICROPHONE_PERMISSION_TIMEOUT"
    ) {
      void streamPromise.then((stream) => {
        stream.getTracks().forEach((track) => track.stop());
      });
    }
    throw error;
  } finally {
    if (timer !== null) window.clearTimeout(timer);
  }
}

function resampleToMono(
  decoded: AudioBuffer,
  targetSampleRate: number,
): Float32Array {
  const sourceLength = decoded.length;
  const targetLength = Math.ceil(sourceLength * targetSampleRate / decoded.sampleRate);
  const target = new Float32Array(targetLength);

  for (let targetIndex = 0; targetIndex < targetLength; targetIndex += 1) {
    const sourcePosition = targetIndex * decoded.sampleRate / targetSampleRate;
    const sourceIndex = Math.floor(sourcePosition);
    const fraction = sourcePosition - sourceIndex;
    const nextIndex = Math.min(sourceIndex + 1, sourceLength - 1);
    let value = 0;

    for (let channel = 0; channel < decoded.numberOfChannels; channel += 1) {
      const samples = decoded.getChannelData(channel);
      value +=
        samples[sourceIndex] * (1 - fraction) +
        samples[nextIndex] * fraction;
    }

    target[targetIndex] = value / decoded.numberOfChannels;
  }

  return target;
}

function encodePcmWav(
  samples: Float32Array,
  sampleRate: number,
): Blob {
  const bytesPerSample = 2;
  const buffer = new ArrayBuffer(44 + samples.length * bytesPerSample);
  const view = new DataView(buffer);

  const writeString = (offset: number, value: string) => {
    for (let index = 0; index < value.length; index += 1) {
      view.setUint8(offset + index, value.charCodeAt(index));
    }
  };

  writeString(0, "RIFF");
  view.setUint32(4, 36 + samples.length * bytesPerSample, true);
  writeString(8, "WAVE");
  writeString(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * bytesPerSample, true);
  view.setUint16(32, bytesPerSample, true);
  view.setUint16(34, 16, true);
  writeString(36, "data");
  view.setUint32(40, samples.length * bytesPerSample, true);

  let offset = 44;
  for (const sample of samples) {
    const clipped = Math.max(-1, Math.min(1, sample));
    view.setInt16(
      offset,
      clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff,
      true,
    );
    offset += bytesPerSample;
  }

  return new Blob([buffer], { type: "audio/wav" });
}

async function decodeAndResample(blob: Blob): Promise<Blob> {
  type AudioContextConstructor = typeof AudioContext;
  const audioContextCtor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: AudioContextConstructor })
      .webkitAudioContext;
  if (!audioContextCtor) {
    throw new Error("VOICE_AUDIO_INVALID");
  }

  const audioContext = new audioContextCtor();
  try {
    const arrayBuffer = await blob.arrayBuffer();
    const decoded = await audioContext.decodeAudioData(arrayBuffer);
    if (!decoded.duration || decoded.duration > MAX_RECORDING_SECONDS) {
      throw new Error("VOICE_AUDIO_TOO_LONG");
    }
    const samples = resampleToMono(decoded, WAV_SAMPLE_RATE);
    return encodePcmWav(samples, WAV_SAMPLE_RATE);
  } catch (error) {
    if (error instanceof Error && error.message === "VOICE_AUDIO_TOO_LONG") {
      throw error;
    }
    throw new Error("VOICE_AUDIO_INVALID", { cause: error });
  } finally {
    await audioContext.close();
  }
}

export class VoiceRecorder {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];
  private timer: number | null = null;
  private stopPromise: Promise<Blob> | null = null;
  private resolveStop: ((blob: Blob) => void) | null = null;
  private rejectStop: ((error: Error) => void) | null = null;

  async start(onAutoStop?: () => void): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      throw new Error("VOICE_RECORDING_UNSUPPORTED");
    }

    const preferredTypes = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
    ];
    const mimeType =
      typeof MediaRecorder.isTypeSupported === "function"
        ? preferredTypes.find((type) => MediaRecorder.isTypeSupported(type))
        : undefined;

    try {
      this.stream = await requestMicrophone();
      this.chunks = [];
      this.recorder = mimeType
        ? new MediaRecorder(this.stream, { mimeType })
        : new MediaRecorder(this.stream);
      this.recorder.addEventListener("dataavailable", (event) => {
        if (event.data.size > 0) this.chunks.push(event.data);
      });
      this.recorder.addEventListener("error", () => {
        this.rejectStop?.(new Error("VOICE_RECORDING_FAILED"));
        this.cleanup();
      });
      this.recorder.addEventListener("stop", () => {
        const captured = new Blob(this.chunks, {
          type: this.recorder?.mimeType || mimeType || "audio/webm",
        });
        this.resolveStop?.(captured);
        this.cleanup();
      });
      this.recorder.start(250);
      this.timer = window.setTimeout(() => {
        onAutoStop?.();
        void this.stop();
      }, MAX_RECORDING_MS);
    } catch (error) {
      this.cleanup();
      if (
        error instanceof Error &&
        error.message === "MICROPHONE_PERMISSION_TIMEOUT"
      ) {
        throw error;
      }
      if (error instanceof DOMException && error.name === "NotAllowedError") {
        throw new Error("MICROPHONE_PERMISSION_DENIED", { cause: error });
      }
      if (error instanceof DOMException && error.name === "NotFoundError") {
        throw new Error("MICROPHONE_NOT_FOUND", { cause: error });
      }
      throw new Error("VOICE_RECORDING_FAILED", { cause: error });
    }
  }

  stop(): Promise<Blob> {
    if (this.stopPromise) return this.stopPromise;
    if (!this.recorder || this.recorder.state === "inactive") {
      return Promise.reject(new Error("VOICE_RECORDING_NOT_ACTIVE"));
    }

    this.stopPromise = new Promise((resolve, reject) => {
      this.resolveStop = resolve;
      this.rejectStop = reject;
      if (this.timer !== null) {
        window.clearTimeout(this.timer);
        this.timer = null;
      }
      this.recorder?.stop();
    });
    return this.stopPromise;
  }

  async stopAndConvert(): Promise<Blob> {
    const captured = await this.stop();
    let wav: Blob;
    try {
      wav = await decodeAndResample(captured);
    } catch (error) {
      if (
        error instanceof Error &&
        (error.message === "VOICE_AUDIO_TOO_LONG" ||
          error.message === "VOICE_AUDIO_INVALID")
      ) {
        throw error;
      }
      throw new Error("VOICE_AUDIO_INVALID", { cause: error });
    }
    if (wav.size > 2 * 1024 * 1024) {
      throw new Error("VOICE_AUDIO_TOO_LARGE");
    }
    return wav;
  }

  cancel(): void {
    if (this.recorder && this.recorder.state !== "inactive") {
      this.recorder.stop();
    }
    this.cleanup();
  }

  private cleanup(): void {
    if (this.timer !== null) {
      window.clearTimeout(this.timer);
      this.timer = null;
    }
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    this.recorder = null;
    this.stopPromise = null;
    this.resolveStop = null;
    this.rejectStop = null;
  }
}
