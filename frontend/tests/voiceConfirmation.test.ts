import assert from "node:assert/strict";
import test from "node:test";
import { resolveTextSpeechLanguage } from "../src/utils/speechSynthesis.js";
import {
  buildVoiceCapturedConfirmation,
  normalizeDetectedVoiceLanguage,
} from "../src/utils/voiceConfirmation.js";

test("normalizeDetectedVoiceLanguage maps short and BCP-47 tags accurately", () => {
  assert.equal(normalizeDetectedVoiceLanguage("mr-IN"), "mr");
  assert.equal(normalizeDetectedVoiceLanguage("mr_IN"), "mr");
  assert.equal(normalizeDetectedVoiceLanguage("mr"), "mr");
  assert.equal(normalizeDetectedVoiceLanguage("hi-IN"), "hi");
  assert.equal(normalizeDetectedVoiceLanguage("hi"), "hi");
  assert.equal(normalizeDetectedVoiceLanguage("en-IN"), "en");
  assert.equal(normalizeDetectedVoiceLanguage("en-US"), "en");
  assert.equal(normalizeDetectedVoiceLanguage("gu-IN"), undefined);
  assert.equal(normalizeDetectedVoiceLanguage(null), undefined);
  assert.equal(normalizeDetectedVoiceLanguage(""), undefined);
});

test("buildVoiceCapturedConfirmation renders localized Hindi confirmation for hi-IN even on English UI", () => {
  const confirmation = buildVoiceCapturedConfirmation({
    detectedLanguage: "hi-IN",
    languageProbability: 0.96,
    preferredLanguage: "en",
    stopReason: "manual",
  });

  assert.equal(confirmation.language, "hi");
  assert.equal(confirmation.messageKey, "voice_captured");
  assert.match(confirmation.text, /आवाज़ कैप्चर हो गई/);
  assert.match(confirmation.text, /पहचानी गई भाषा: hi-IN \(96%\)/);
  assert.doesNotMatch(confirmation.text, /Voice captured|Detected language/);

  const speechLang = resolveTextSpeechLanguage(confirmation.text, confirmation.language);
  assert.equal(speechLang.contentLanguage, "hi");
  assert.equal(speechLang.translationMissing, false);
});

test("buildVoiceCapturedConfirmation renders localized Marathi confirmation for mr-IN even on English UI", () => {
  const confirmation = buildVoiceCapturedConfirmation({
    detectedLanguage: "mr-IN",
    languageProbability: 0.94,
    preferredLanguage: "en",
    stopReason: "silence",
  });

  assert.equal(confirmation.language, "mr");
  assert.equal(confirmation.messageKey, "voice_captured");
  assert.match(confirmation.text, /आवाज कॅप्चर झाला/);
  assert.match(confirmation.text, /ओळखलेली भाषा: mr-IN \(94%\)/);
  assert.doesNotMatch(confirmation.text, /Voice captured|Detected language/);

  const speechLang = resolveTextSpeechLanguage(confirmation.text, confirmation.language);
  assert.equal(speechLang.contentLanguage, "mr");
  assert.equal(speechLang.translationMissing, false);
});

test("buildVoiceCapturedConfirmation keeps English confirmation for en-IN even on Hindi/Marathi UI", () => {
  for (const uiLang of ["en", "hi", "mr"] as const) {
    const confirmation = buildVoiceCapturedConfirmation({
      detectedLanguage: "en-IN",
      languageProbability: 0.95,
      preferredLanguage: uiLang,
      stopReason: "manual",
    });

    assert.equal(confirmation.language, "en");
    assert.equal(confirmation.messageKey, "voice_captured");
    assert.match(confirmation.text, /^Voice captured\. Detected language: en-IN \(95%\)\./);

    const speechLang = resolveTextSpeechLanguage(confirmation.text, confirmation.language);
    assert.equal(speechLang.contentLanguage, "en");
    assert.equal(speechLang.translationMissing, false);
  }
});

test("buildVoiceCapturedConfirmation handles max_duration segments, fallback, and missing probability", () => {
  const hiSegment = buildVoiceCapturedConfirmation({
    detectedLanguage: "hi-IN",
    languageProbability: null,
    preferredLanguage: "en",
    stopReason: "max_duration",
  });
  assert.equal(hiSegment.language, "hi");
  assert.equal(hiSegment.messageKey, "voice_captured_segment");
  assert.match(hiSegment.text, /30 सेकंड/);
  assert.doesNotMatch(hiSegment.text, /%/);

  const mrSegment = buildVoiceCapturedConfirmation({
    detectedLanguage: "mr-IN",
    preferredLanguage: "en",
    stopReason: "max_duration",
  });
  assert.equal(mrSegment.language, "mr");
  assert.equal(mrSegment.messageKey, "voice_captured_segment");
  assert.match(mrSegment.text, /30 सेकंदांचा/);

  // Unsupported language keeps preferred UI language so text and metadata always match
  const unsupportedOnEn = buildVoiceCapturedConfirmation({
    detectedLanguage: "gu-IN",
    languageProbability: 0.9,
    preferredLanguage: "en",
  });
  assert.equal(unsupportedOnEn.language, "en");
  assert.match(unsupportedOnEn.text, /^Voice captured\. Detected language: gu-IN \(90%\)\./);
  assert.equal(
    resolveTextSpeechLanguage(unsupportedOnEn.text, unsupportedOnEn.language).translationMissing,
    false,
  );

  // Undetected language with fallback flag preserves preferred language in Marathi
  const fallbackOnMr = buildVoiceCapturedConfirmation({
    detectedLanguage: null,
    languageFallbackUsed: true,
    preferredLanguage: "mr",
  });
  assert.equal(fallbackOnMr.language, "mr");
  assert.match(fallbackOnMr.text, /भाषा स्पष्टपणे ओळखता आली नाही/);
  assert.equal(
    resolveTextSpeechLanguage(fallbackOnMr.text, fallbackOnMr.language).translationMissing,
    false,
  );
});
