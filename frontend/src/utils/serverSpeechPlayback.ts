/**
 * Ephemeral in-memory playback for server-synthesized audio.
 * Never persists audio to localStorage, IndexedDB, Cache API, or disk.
 */

export type AudioElementLike = {
  onended: (() => void) | null;
  onerror: (() => void) | null;
  play: () => Promise<void> | void;
  pause: () => void;
  src: string;
};

export type ActiveAudioHandle = {
  stop: () => void;
};

export type PlayBase64AudioOptions = {
  onStart?: () => void;
  onEnd?: () => void;
  onError?: () => void;
  createObjectURL?: (blob: Blob) => string;
  revokeObjectURL?: (url: string) => void;
  createAudio?: (url: string) => AudioElementLike;
  decodeBase64?: (b64: string) => Uint8Array;
};

function defaultDecodeBase64(b64: string): Uint8Array {
  const cleaned = b64.replace(/\s+/g, "");
  const binary = atob(cleaned);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function playBase64Audio(
  audioBase64: string,
  contentType: string,
  options: PlayBase64AudioOptions = {},
): ActiveAudioHandle | null {
  if (!audioBase64.trim() || !contentType.trim()) {
    options.onError?.();
    return null;
  }

  const decode = options.decodeBase64 ?? defaultDecodeBase64;
  const createURL =
    options.createObjectURL ??
    (typeof URL !== "undefined" && typeof URL.createObjectURL === "function"
      ? (blob: Blob) => URL.createObjectURL(blob)
      : null);
  const revokeURL =
    options.revokeObjectURL ??
    (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function"
      ? (url: string) => URL.revokeObjectURL(url)
      : () => {});
  const createAudio =
    options.createAudio ??
    (typeof Audio !== "undefined"
      ? (url: string) => new Audio(url) as unknown as AudioElementLike
      : null);

  if (!createURL || !createAudio) {
    options.onError?.();
    return null;
  }

  let bytes: Uint8Array;
  try {
    bytes = decode(audioBase64);
  } catch {
    options.onError?.();
    return null;
  }
  if (bytes.byteLength === 0) {
    options.onError?.();
    return null;
  }

  const arrayBuffer = bytes.buffer.slice(
    bytes.byteOffset,
    bytes.byteOffset + bytes.byteLength,
  ) as ArrayBuffer;
  const blob = new Blob([arrayBuffer], { type: contentType });
  const objectUrl = createURL(blob);
  const audio = createAudio(objectUrl);

  let disposed = false;
  const cleanup = () => {
    if (disposed) return;
    disposed = true;
    audio.onended = null;
    audio.onerror = null;
    try {
      audio.pause();
    } catch {
      // Ignore pause errors on torn-down media elements.
    }
    audio.src = "";
    revokeURL(objectUrl);
  };

  audio.onended = () => {
    cleanup();
    options.onEnd?.();
  };
  audio.onerror = () => {
    cleanup();
    options.onError?.();
  };

  try {
    const result = audio.play();
    options.onStart?.();
    if (result && typeof (result as Promise<void>).catch === "function") {
      (result as Promise<void>).catch(() => {
        if (!disposed) {
          cleanup();
          options.onError?.();
        }
      });
    }
  } catch {
    cleanup();
    options.onError?.();
    return null;
  }

  return {
    stop() {
      if (disposed) return;
      cleanup();
    },
  };
}

export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const record = err as { name?: unknown; code?: unknown };
  return record.name === "AbortError" || record.name === "CanceledError" || record.code === "ERR_CANCELED";
}
