import assert from "node:assert/strict";
import test from "node:test";
import { resolveTextSpeechLanguage } from "../src/utils/speechSynthesis.js";
import {
  buildDraftSummaryDisplayText,
  buildSubmissionConfirmationText,
  buildVoiceCapturedConfirmation,
  isSensitiveDraftCategory,
  localizeStatusLabel,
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

test("buildSubmissionConfirmationText produces genuine Hindi, Marathi, and English text without inventing fields", () => {
  const hi = buildSubmissionConfirmationText({
    language: "hi",
    trackingNumber: "NS-2027-000123",
    status: "SUBMITTED",
    departmentName: "Water Supply Department",
    slaDays: 7,
  });
  assert.equal(hi.language, "hi");
  assert.match(hi.text, /आपकी शिकायत दर्ज कर ली गई है/);
  assert.match(hi.text, /NS-2027-000123/);
  assert.match(hi.text, /दर्ज की गई/);
  assert.match(hi.text, /Water Supply Department/);
  assert.match(hi.text, /7 दिन/);
  const hiLang = resolveTextSpeechLanguage(hi.text, hi.language);
  assert.equal(hiLang.contentLanguage, "hi");
  assert.equal(hiLang.translationMissing, false);

  const mr = buildSubmissionConfirmationText({
    language: "mr",
    trackingNumber: "NS-2027-000124",
    status: "SUBMITTED",
    departmentName: "Water Supply Department",
    slaDays: 5,
  });
  assert.equal(mr.language, "mr");
  assert.match(mr.text, /तुमची तक्रार नोंदवली गेली आहे/);
  assert.match(mr.text, /नोंदवली/);
  const mrLang = resolveTextSpeechLanguage(mr.text, mr.language);
  assert.equal(mrLang.contentLanguage, "mr");
  assert.equal(mrLang.translationMissing, false);

  const en = buildSubmissionConfirmationText({
    language: "en",
    trackingNumber: "NS-2027-000125",
    status: "SUBMITTED",
    departmentName: "Water Supply Department",
    slaDays: 7,
  });
  assert.equal(en.language, "en");
  assert.match(en.text, /^Your grievance has been submitted\./);
  const enLang = resolveTextSpeechLanguage(en.text, en.language);
  assert.equal(enLang.contentLanguage, "en");
  assert.equal(enLang.translationMissing, false);

  // Missing optional fields must NEVER be invented
  const minimalHi = buildSubmissionConfirmationText({
    language: "hi",
    trackingNumber: "NS-2027-000999",
    status: "SUBMITTED",
    departmentName: null,
    slaDays: null,
  });
  assert.doesNotMatch(minimalHi.text, /विभाग|समय सीमा|समाधान हुआ/);
  assert.equal(localizeStatusLabel("IN_PROGRESS", "hi"), "प्रगति पर");

  // Untranslated English officer resolution must NEVER be mislabeled as Hindi
  const untranslated = resolveTextSpeechLanguage(
    "Replaced the burst water pipeline section and restored supply.",
    "hi",
  );
  assert.equal(untranslated.contentLanguage, "en");
  assert.equal(untranslated.translationMissing, true);
});

test("buildDraftSummaryDisplayText localizes category/district in mr/hi/en and avoids Nanded, Nanded", () => {
  const mrSummary = buildDraftSummaryDisplayText({
    language: "mr",
    title: "नांदेड स्टेशनजवळ एक पाण्याची पाईप फुटली आहे.",
    categoryId: "C003",
    categoryName: "Water Supply",
    subcategory: "Pipeline Leakage",
    departmentName: "Water Supply Department",
    talukaName: "Nanded",
  });
  assert.match(mrSummary, /पाणीपुरवठा — पाइपलाइन गळती \(Water Supply Department\)/);
  assert.match(mrSummary, /ठिकाण: नांदेड जिल्हा/);
  assert.doesNotMatch(mrSummary, /Nanded, Nanded/);
  assert.doesNotMatch(mrSummary, /श्रेणी: Water Supply/);
  assert.equal(resolveTextSpeechLanguage(mrSummary, "mr").contentLanguage, "mr");
  assert.equal(resolveTextSpeechLanguage(mrSummary, "mr").translationMissing, false);

  const hiSummary = buildDraftSummaryDisplayText({
    language: "hi",
    title: "हदगाव में पानी की पाइपलाइन फट गई है।",
    categoryId: "C003",
    categoryName: "Water Supply",
    subcategory: "Pipeline Leakage",
    departmentName: "Water Supply Department",
    talukaName: "Hadgaon",
  });
  assert.match(hiSummary, /जल आपूर्ति — पाइपलाइन लीकेज \(Water Supply Department\)/);
  assert.match(hiSummary, /स्थान: Hadgaon, नांदेड जिला/);
  assert.equal(resolveTextSpeechLanguage(hiSummary, "hi").contentLanguage, "hi");
  assert.equal(resolveTextSpeechLanguage(hiSummary, "hi").translationMissing, false);

  const enSummary = buildDraftSummaryDisplayText({
    language: "en",
    title: "Water pipe burst near Nanded station.",
    categoryId: "C003",
    categoryName: "Water Supply",
    subcategory: "Pipeline Leakage",
    departmentName: "Water Supply Department",
    talukaName: "Nanded",
  });
  assert.match(enSummary, /Water Supply — Pipeline Leakage \(Water Supply Department\)/);
  assert.match(enSummary, /Location: Nanded District/);
  assert.doesNotMatch(enSummary, /Nanded, Nanded/);

  assert.equal(isSensitiveDraftCategory("C017"), true);
  assert.equal(isSensitiveDraftCategory("C018"), true);
  assert.equal(isSensitiveDraftCategory("C026"), true);
  assert.equal(isSensitiveDraftCategory("C030"), true);
  assert.equal(isSensitiveDraftCategory("C003"), false);
});
