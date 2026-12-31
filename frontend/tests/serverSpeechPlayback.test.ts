import assert from "node:assert/strict";
import test from "node:test";
import {
  isAbortError,
  playBase64Audio,
  type AudioElementLike,
} from "../src/utils/serverSpeechPlayback.js";

test("playBase64Audio plays ephemeral in-memory audio and revokes URL on end", () => {
  const events: string[] = [];
  let createdBlob: Blob | null = null;
  let audioRef: AudioElementLike | null = null;

  const handle = playBase64Audio(
    Buffer.from("RIFFfakewav").toString("base64"),
    "audio/wav",
    {
      createObjectURL(blob) {
        createdBlob = blob;
        return "blob:ephemeral-1";
      },
      revokeObjectURL(url) {
        events.push(`revoke:${url}`);
      },
      createAudio(url) {
        const audio: AudioElementLike = {
          src: url,
          onended: null,
          onerror: null,
          play() {
            events.push(`play:${url}`);
          },
          pause() {
            events.push(`pause:${url}`);
          },
        };
        audioRef = audio;
        return audio;
      },
      onStart: () => events.push("start"),
      onEnd: () => events.push("end"),
      onError: () => events.push("error"),
    },
  );

  assert.ok(handle);
  assert.ok(createdBlob);
  assert.equal((createdBlob as Blob).type, "audio/wav");
  assert.ok(audioRef);
  assert.deepEqual(events, ["play:blob:ephemeral-1", "start"]);

  (audioRef as AudioElementLike).onended?.();
  assert.deepEqual(events, [
    "play:blob:ephemeral-1",
    "start",
    "pause:blob:ephemeral-1",
    "revoke:blob:ephemeral-1",
    "end",
  ]);
});

test("playBase64Audio stop() cancels playback and revokes object URL immediately", () => {
  const revoked: string[] = [];
  let paused = false;

  const handle = playBase64Audio(
    Buffer.from("RIFFfakewav").toString("base64"),
    "audio/wav",
    {
      createObjectURL: () => "blob:ephemeral-2",
      revokeObjectURL: (url) => revoked.push(url),
      createAudio: (url) => ({
        src: url,
        onended: null,
        onerror: null,
        play() {},
        pause() {
          paused = true;
        },
      }),
    },
  );

  assert.ok(handle);
  handle.stop();
  assert.equal(paused, true);
  assert.deepEqual(revoked, ["blob:ephemeral-2"]);
});

test("playBase64Audio handles invalid base64 and rejected play() safely", async () => {
  let errors = 0;
  const bad = playBase64Audio("", "audio/wav", {
    onError: () => {
      errors += 1;
    },
  });
  assert.equal(bad, null);
  assert.equal(errors, 1);

  const revoked: string[] = [];
  playBase64Audio(Buffer.from("RIFFfake").toString("base64"), "audio/wav", {
    createObjectURL: () => "blob:ephemeral-3",
    revokeObjectURL: (url) => revoked.push(url),
    createAudio: (url) => ({
      src: url,
      onended: null,
      onerror: null,
      play: () => Promise.reject(new Error("autoplay blocked")),
      pause() {},
    }),
    onError: () => {
      errors += 1;
    },
  });

  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(errors, 2);
  assert.deepEqual(revoked, ["blob:ephemeral-3"]);
});

test("isAbortError detects AbortError and Axios cancellation", () => {
  assert.equal(isAbortError({ name: "AbortError" }), true);
  assert.equal(isAbortError({ name: "CanceledError" }), true);
  assert.equal(isAbortError({ code: "ERR_CANCELED" }), true);
  assert.equal(isAbortError(new Error("network down")), false);
  assert.equal(isAbortError(null), false);
});
