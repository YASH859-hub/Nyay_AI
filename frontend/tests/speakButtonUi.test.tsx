import assert from "node:assert/strict";
import test from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import SpeakButton from "../src/components/citizen/SpeakButton";
import { LanguageProvider } from "../src/i18n/LanguageContext";
import { translations, type Language } from "../src/i18n/translations";
import { resolveTextSpeechLanguage } from "../src/utils/speechSynthesis";
import {
  buildDraftSummaryDisplayText,
  buildSubmissionConfirmationText,
  buildVoiceCapturedConfirmation,
} from "../src/utils/voiceConfirmation";

class FakeUtterance {
  text: string;
  constructor(text: string) {
    this.text = text;
  }
}

function withSpeechEnv(
  uiLanguage: Language,
  voices: SpeechSynthesisVoice[],
  fn: () => void,
) {
  const origWindow = (globalThis as { window?: unknown }).window;
  const origLocalStorage = (globalThis as { localStorage?: unknown }).localStorage;
  const origUtterance = (globalThis as { SpeechSynthesisUtterance?: unknown })
    .SpeechSynthesisUtterance;

  (globalThis as { localStorage?: unknown }).localStorage = {
    getItem(key: string) {
      return key === "nyay-saathi-language" ? uiLanguage : null;
    },
    setItem() {},
    removeItem() {},
  };
  (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
    FakeUtterance;
  (globalThis as { window?: unknown }).window = {
    speechSynthesis: {
      speaking: false,
      pending: false,
      cancel() {},
      getVoices() {
        return voices;
      },
      speak() {},
      addEventListener() {},
      removeEventListener() {},
    },
  };

  try {
    fn();
  } finally {
    (globalThis as { window?: unknown }).window = origWindow;
    (globalThis as { localStorage?: unknown }).localStorage = origLocalStorage;
    (globalThis as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance =
      origUtterance;
  }
}

function renderSpeak(
  uiLanguage: Language,
  props: {
    text: string;
    language?: Language;
    preferredLanguage?: Language;
    showVoiceSelector?: boolean;
    compact?: boolean;
  },
): string {
  return renderToStaticMarkup(
    <LanguageProvider>
      <SpeakButton {...props} />
    </LanguageProvider>,
  );
}

const WARNING_COLOR_RE = /#92400e|#991b1b|#dc2626|#ef4444|#b91c1c|#b45309/i;

test("SpeakButton shows actual en-US voice name/locale with no orange/red warning notice on regional fallback", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  for (const uiLang of ["en", "hi", "mr"] as const) {
    withSpeechEnv(uiLang, enUsOnly, () => {
      const html = renderSpeak(uiLang, {
        text: "Hello! I am Saathi. Please describe your grievance.",
        preferredLanguage: "en",
        showVoiceSelector: true,
      });

      assert.doesNotMatch(html, /disabled=""/, `button should stay enabled for ${uiLang} UI with en-US English text`);
      assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
      assert.doesNotMatch(html, /not an Indian/i);
    });
  }
});

test("SpeakButton compact mode (e.g. Saathi welcome) shows actual voice name/locale in neutral UI without warnings", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("en", enUsOnly, () => {
    const html = renderSpeak("en", {
      text: "Hello! I am Saathi. Describe or speak your problem.",
      preferredLanguage: "en",
      compact: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.match(html, /color:#64748b/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton enables same-language Hindi and Marathi regional fallback with neutral voice display and no warnings", () => {
  const regionalVoices = [
    {
      name: "Hindi Regional",
      lang: "hi",
      voiceURI: "hi-gen",
      localService: true,
    } as SpeechSynthesisVoice,
    {
      name: "Marathi Regional",
      lang: "mr-XX",
      voiceURI: "mr-xx",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("hi", regionalVoices, () => {
    const html = renderSpeak("hi", {
      text: "सड़क की मरम्मत पूरी हो गई है।",
      preferredLanguage: "hi",
      showVoiceSelector: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Hindi Regional \(hi\)/);
    assert.doesNotMatch(html, /Marathi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  withSpeechEnv("mr", regionalVoices, () => {
    const html = renderSpeak("mr", {
      text: "पाण्याची पाइपलाइन फुटली आहे.",
      preferredLanguage: "mr",
      showVoiceSelector: true,
    });

    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Marathi Regional \(mr-XX\)/);
    assert.doesNotMatch(html, /Hindi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  // With only Hindi and Marathi installed, English stays disabled with no warning UI
  withSpeechEnv("en", regionalVoices, () => {
    const html = renderSpeak("en", {
      text: "Official resolution text.",
      preferredLanguage: "en",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Hindi Regional|Marathi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton prefers exact en-IN voice and keeps exact name/locale options visible without warnings", () => {
  const mixedVoices = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
    {
      name: "Microsoft Heera - English (India)",
      lang: "en-IN",
      voiceURI: "heera-in",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("en", mixedVoices, () => {
    const html = renderSpeak("en", {
      text: "Water supply has been restored.",
      preferredLanguage: "en",
      showVoiceSelector: true,
    });

    assert.match(html, /Auto: Microsoft Heera - English \(India\) \(en-IN\)/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton disables playback without orange/red alert when no voice exists for Marathi or Hindi", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  withSpeechEnv("mr", enUsOnly, () => {
    const html = renderSpeak("mr", {
      text: "पाण्याची पाइपलाइन फुटली आहे.",
      preferredLanguage: "mr",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderSpeak("hi", {
      text: "सड़क की मरम्मत पूरी हो गई है।",
      preferredLanguage: "hi",
      showVoiceSelector: true,
    });

    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /<select/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});

test("SpeakButton disables playback without orange/red alert when browser has zero voices", () => {
  for (const [lang, text] of [
    ["en", "Official resolution text."],
    ["hi", "सड़क की मरम्मत पूरी हो गई है।"],
    ["mr", "पाण्याची पाइपलाइन फुटली आहे."],
  ] as const) {
    withSpeechEnv(lang, [], () => {
      const html = renderSpeak(lang, {
        text,
        preferredLanguage: lang,
        showVoiceSelector: true,
      });

      assert.match(html, /disabled=""/);
      assert.doesNotMatch(html, /<select/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
    });
  }
});

test("Saathi screenshot cases: localized welcome greeting for en, hi, mr uses same-language fallback with no orange/red or missing-translation notices", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];
  const withHiMrRegional = [
    ...enUsOnly,
    { name: "Hindi Regional", lang: "hi", voiceURI: "hi-gen", localService: true } as SpeechSynthesisVoice,
    { name: "Marathi Regional", lang: "mr-XX", voiceURI: "mr-xx", localService: true } as SpeechSynthesisVoice,
  ];

  // Case 1: English screenshot — en-US allowed, neutral voice label, no warnings
  assert.equal(resolveTextSpeechLanguage(translations.en.saathiWelcome, "en").contentLanguage, "en");
  assert.equal(resolveTextSpeechLanguage(translations.en.saathiWelcome, "en").translationMissing, false);
  withSpeechEnv("en", enUsOnly, () => {
    const html = renderSpeak("en", {
      text: translations.en.saathiWelcome,
      language: "en",
      preferredLanguage: "en",
      compact: true,
    });
    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.match(html, /color:#64748b/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
    assert.doesNotMatch(html, /translation/i);
  });

  // Case 2: Hindi screenshot — localized Hindi greeting, no en-US cross-language playback, no alerts
  assert.match(translations.hi.saathiWelcome, /नमस्ते! मैं साथी हूँ/);
  assert.equal(resolveTextSpeechLanguage(translations.hi.saathiWelcome, "hi").contentLanguage, "hi");
  assert.equal(resolveTextSpeechLanguage(translations.hi.saathiWelcome, "hi").translationMissing, false);
  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderSpeak("hi", {
      text: translations.hi.saathiWelcome,
      language: "hi",
      preferredLanguage: "hi",
      compact: true,
    });
    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
    assert.doesNotMatch(html, /अनुवाद/);
  });
  withSpeechEnv("hi", withHiMrRegional, () => {
    const html = renderSpeak("hi", {
      text: translations.hi.saathiWelcome,
      language: "hi",
      preferredLanguage: "hi",
      compact: true,
    });
    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Hindi Regional \(hi\)/);
    assert.doesNotMatch(html, /Microsoft David|Marathi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  // Case 3: Marathi screenshot — localized Marathi greeting, no en-US cross-language playback, no alerts
  assert.match(translations.mr.saathiWelcome, /नमस्कार! मी साथी आहे/);
  assert.equal(resolveTextSpeechLanguage(translations.mr.saathiWelcome, "mr").contentLanguage, "mr");
  assert.equal(resolveTextSpeechLanguage(translations.mr.saathiWelcome, "mr").translationMissing, false);
  withSpeechEnv("mr", enUsOnly, () => {
    const html = renderSpeak("mr", {
      text: translations.mr.saathiWelcome,
      language: "mr",
      preferredLanguage: "mr",
      compact: true,
    });
    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
    assert.doesNotMatch(html, /भाषांतर/);
  });
  withSpeechEnv("mr", withHiMrRegional, () => {
    const html = renderSpeak("mr", {
      text: translations.mr.saathiWelcome,
      language: "mr",
      preferredLanguage: "mr",
      compact: true,
    });
    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Marathi Regional \(mr-XX\)/);
    assert.doesNotMatch(html, /Microsoft David|Hindi Regional/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });

  // Honesty check: English text is never marked as Hindi/Marathi and any notice stays neutral (no orange/red)
  const untranslatedEnOnHi = resolveTextSpeechLanguage(translations.en.saathiWelcome, "hi");
  assert.equal(untranslatedEnOnHi.contentLanguage, "en");
  assert.equal(untranslatedEnOnHi.translationMissing, true);
  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderSpeak("hi", {
      text: translations.en.saathiWelcome,
      preferredLanguage: "hi",
      compact: true,
    });
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.match(html, /color:#475569/);
  });
});

test("SpeakButton stays enabled on devices without Hindi/Marathi voices when authorized server speechSource is provided", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  for (const lang of ["hi", "mr"] as const) {
    withSpeechEnv(lang, enUsOnly, () => {
      const html = renderToStaticMarkup(
        <LanguageProvider>
          <SpeakButton
            compact
            language={lang}
            preferredLanguage={lang}
            speechSource={{
              kind: "ui_message",
              messageKey: "saathi_welcome",
              language: lang,
            }}
            text={translations[lang].saathiWelcome}
          />
        </LanguageProvider>,
      );
      assert.doesNotMatch(html, /disabled=""/);
      assert.doesNotMatch(html, /Microsoft David/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
    });
  }
});

test("Voice captured confirmation SpeakButton matches hi-IN, mr-IN, and en-IN without translation-missing notice", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  // Hindi and Marathi confirmations: localized text + speechSource enables Sarvam TTS,
  // zero translation-missing notice, zero orange/red warning, never shows en-US voice.
  for (const [detectedLocale, expectedLang] of [
    ["hi-IN", "hi"],
    ["mr-IN", "mr"],
  ] as const) {
    const confirmation = buildVoiceCapturedConfirmation({
      detectedLanguage: detectedLocale,
      languageProbability: 0.96,
      preferredLanguage: "en",
      stopReason: "manual",
    });
    assert.equal(confirmation.language, expectedLang);

    withSpeechEnv("en", enUsOnly, () => {
      const html = renderToStaticMarkup(
        <LanguageProvider>
          <SpeakButton
            compact
            language={confirmation.language}
            preferredLanguage={confirmation.language}
            speechSource={{
              kind: "ui_message",
              messageKey: confirmation.messageKey,
              language: confirmation.language,
            }}
            text={confirmation.text}
          />
        </LanguageProvider>,
      );

      assert.doesNotMatch(html, /disabled=""/);
      assert.doesNotMatch(html, /Microsoft David/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
      assert.doesNotMatch(html, /translation|अनुवाद|भाषांतर/i);
    });
  }

  // English confirmation on Hindi UI: stays English, uses en-US neutrally, no false translation notice.
  const enConfirmation = buildVoiceCapturedConfirmation({
    detectedLanguage: "en-IN",
    languageProbability: 0.95,
    preferredLanguage: "hi",
    stopReason: "manual",
  });
  assert.equal(enConfirmation.language, "en");
  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderToStaticMarkup(
      <LanguageProvider>
        <SpeakButton
          compact
          language={enConfirmation.language}
          preferredLanguage={enConfirmation.language}
          speechSource={{
            kind: "ui_message",
            messageKey: enConfirmation.messageKey,
            language: enConfirmation.language,
          }}
          text={enConfirmation.text}
        />
      </LanguageProvider>,
    );

    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
    assert.doesNotMatch(html, /translation|अनुवाद|भाषांतर/i);
  });
});

test("Post-submit confirmation SpeakButton speaks Hindi/Marathi via Sarvam source and keeps English in English without warnings", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "Microsoft David - English (United States)",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  for (const lang of ["hi", "mr"] as const) {
    const confirm = buildSubmissionConfirmationText({
      language: lang,
      trackingNumber: "NS-2027-000123",
      status: "SUBMITTED",
      departmentName: "Water Supply Department",
      slaDays: 7,
    });
    withSpeechEnv("en", enUsOnly, () => {
      const html = renderToStaticMarkup(
        <LanguageProvider>
          <SpeakButton
            compact
            language={confirm.language}
            preferredLanguage={confirm.language}
            speechSource={{
              kind: "submission_confirmation",
              grievanceId: "80000000-0000-4000-8000-000000000010",
              language: confirm.language,
            }}
            text={confirm.text}
          />
        </LanguageProvider>,
      );
      assert.doesNotMatch(html, /disabled=""/);
      assert.doesNotMatch(html, /Microsoft David/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
      assert.doesNotMatch(html, /translation|अनुवाद|भाषांतर/i);
    });
  }

  const enConfirm = buildSubmissionConfirmationText({
    language: "en",
    trackingNumber: "NS-2027-000123",
    status: "SUBMITTED",
    departmentName: "Water Supply Department",
    slaDays: 7,
  });
  withSpeechEnv("hi", enUsOnly, () => {
    const html = renderToStaticMarkup(
      <LanguageProvider>
        <SpeakButton
          compact
          language={enConfirm.language}
          preferredLanguage={enConfirm.language}
          speechSource={{
            kind: "submission_confirmation",
            grievanceId: "80000000-0000-4000-8000-000000000010",
            language: enConfirm.language,
          }}
          text={enConfirm.text}
        />
      </LanguageProvider>,
    );
    assert.doesNotMatch(html, /disabled=""/);
    assert.match(html, /Microsoft David - English \(United States\) \(en-US\)/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
    assert.doesNotMatch(html, /translation|अनुवाद|भाषांतर/i);
  });
});

test("Screenshot reproduction: Marathi and Hindi analysis/summary bubbles stay enabled via safe TTS and sensitive draft falls back cleanly", () => {
  const enUsOnly = [
    {
      name: "Microsoft David - English (United States)",
      lang: "en-US",
      voiceURI: "david-us",
      localService: true,
    } as SpeechSynthesisVoice,
  ];

  for (const lang of ["mr", "hi"] as const) {
    // 1. "तुमच्या तक्रारीचे विश्लेषण..." bubble stays enabled with ui_message chat_analyzing
    withSpeechEnv(lang, enUsOnly, () => {
      const html = renderToStaticMarkup(
        <LanguageProvider>
          <SpeakButton
            compact
            language={lang}
            preferredLanguage={lang}
            speechSource={{
              kind: "ui_message",
              messageKey: "chat_analyzing",
              language: lang,
            }}
            text={translations[lang].chatAnalyzing}
          />
        </LanguageProvider>,
      );
      assert.doesNotMatch(html, /disabled=""/);
      assert.doesNotMatch(html, /Microsoft David/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
    });

    // 2. Draft summary bubble stays enabled with master-grounded draft_summary source
    const summaryText = buildDraftSummaryDisplayText({
      language: lang,
      title: lang === "mr" ? "नांदेड स्टेशनजवळ एक पाण्याची पाईप फुटली आहे." : "पाइपलाइन फट गई है।",
      categoryId: "C003",
      categoryName: "Water Supply",
      subcategory: "Pipeline Leakage",
      departmentName: "Water Supply Department",
      talukaName: "Nanded",
    });
    withSpeechEnv(lang, enUsOnly, () => {
      const html = renderToStaticMarkup(
        <LanguageProvider>
          <SpeakButton
            compact
            language={lang}
            preferredLanguage={lang}
            speechSource={{
              kind: "draft_summary",
              categoryId: "C003",
              talukaName: "Nanded",
              language: lang,
            }}
            text={summaryText}
          />
        </LanguageProvider>,
      );
      assert.doesNotMatch(html, /disabled=""/);
      assert.doesNotMatch(html, /Microsoft David/);
      assert.doesNotMatch(html, WARNING_COLOR_RE);
      assert.doesNotMatch(html, /role="status"/);
    });
  }

  // 3. Honest no-audio fallback when sensitive draft omits speechSource and device has no mr/hi voice
  withSpeechEnv("mr", enUsOnly, () => {
    const html = renderToStaticMarkup(
      <LanguageProvider>
        <SpeakButton
          compact
          language="mr"
          preferredLanguage="mr"
          text="मी तुमच्या तक्रारीचे तपशील तयार केले आहेत."
        />
      </LanguageProvider>,
    );
    assert.match(html, /disabled=""/);
    assert.doesNotMatch(html, /Microsoft David/);
    assert.doesNotMatch(html, WARNING_COLOR_RE);
    assert.doesNotMatch(html, /role="status"/);
  });
});
