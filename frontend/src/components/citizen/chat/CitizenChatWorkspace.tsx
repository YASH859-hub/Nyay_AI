import { useCallback, useEffect, useRef, useState } from "react";
import {
  Camera,
  CheckCircle2,
  Clock3,
  Edit3,
  FileText,
  ImagePlus,
  LoaderCircle,
  MapPin,
  MessageCircle,
  Mic,
  Plus,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { citizenApi } from "../../../api/citizen";
import type {
  CitizenAIResolutionGuidance,
  CitizenGrievanceDetail,
  CitizenGrievanceSummary,
  CitizenResolutionSpeechText,
  CitizenSpeechSource,
  CitizenTimelineEvent,
  PolicyEvaluateResponse,
  PolicyIntakeSchemaResponse,
} from "../../../api/citizen";
import { translations, type Language } from "../../../i18n/translations";
import {
  buildDraftSummaryDisplayText,
  buildSubmissionConfirmationText,
  buildVoiceCapturedConfirmation,
  isSensitiveDraftCategory,
  localizeStatusLabel,
  normalizeDetectedVoiceLanguage,
} from "../../../utils/voiceConfirmation";
import { useLanguage } from "../../../i18n/LanguageContext";
import { getLocalizedCategoryLabel } from "../../../i18n/masterLabels";
import SpeakButton from "../SpeakButton";
import {
  CHAT_VOICE_MAX_SECONDS,
  ChatAutoVoiceRecorder,
} from "../../../utils/chatVoiceRecorder";
import {
  getCitizenPermissionsSnapshot,
  requestCitizenDevicePermissions,
  subscribeCitizenPermissions,
  type CitizenPermissionsSnapshot,
} from "../../../utils/citizenPermissions";
import ReviewConfirmScreen from "../submit/ReviewConfirmScreen";
import SubmissionReceiptScreen from "../submit/SubmissionReceiptScreen";
import { useSubmitGrievanceState } from "../submit/useSubmitGrievanceState";
import DynamicPolicyQuestions from "./DynamicPolicyQuestions";
import AIResolutionGuidanceCard from "../AIResolutionGuidanceCard";
import "../../../citizen-submit.css";
import "./citizen-chat.css";

type Message = {
  id: number;
  sender: "assistant" | "citizen";
  text: string;
  language?: "en" | "hi" | "mr";
  speechSource?: CitizenSpeechSource;
};

const IDLE_WAVEFORM = new Array<number>(18).fill(0.14);

export default function CitizenChatWorkspace() {
  const form = useSubmitGrievanceState();
  const { language, setLanguage, t } = useLanguage();
  const copy = {
    en: {
      title: "Saathi Assistant",
      subtitle: "Your grievance assistance companion",
      space: "YOUR SPACE",
      current: "Current conversation",
      complaints: "My complaints",
      drafts: "Saved drafts",
      summaryTitle: "Auto-filled grievance summary",
      summaryHint:
        "We filled these details from your message and location. Review them or click Edit to change anything.",
      editDetails: "Edit details",
      doneEditing: "Done editing",
      grievanceTitle: "Grievance title",
      category: "Category & department",
      taluka: "Taluka",
      districtLabel: "Nanded District",
      location: "Location",
      detect: "Re-detect GPS",
      selectTaluka: "Select your taluka",
      address: "Locality / landmark",
      confirmLocation: "I confirm these grievance and location details are accurate.",
      evidence: "Supporting photo (optional)",
      takePhoto: "Take photo",
      uploadPhoto: "Upload image",
      evaluate: "Verify policy answers",
      review: "Review & Confirm",
      placeholder: "Describe or speak your problem...",
      disclaimer:
        "Your grievance is submitted only after your review and explicit confirmation.",
      listeningSpeak: "Listening — speak now...",
      listeningAuto: "Recording — stops automatically when you pause",
      transcribing: "Transcribing your voice...",
      voiceConsentPrompt:
        "Allow voice recording & transcription? Your speech becomes editable text and never submits automatically.",
      voiceConsentAllow: "Allow & start speaking",
      enablePermissions: "Enable Location & Camera",
    },
    hi: {
      title: "साथी सहायक",
      subtitle: "आपका शिकायत सहायता साथी",
      space: "आपकी जगह",
      current: "वर्तमान बातचीत",
      complaints: "मेरी शिकायतें",
      drafts: "सहेजे गए ड्राफ्ट",
      summaryTitle: "स्वतः भरा गया शिकायत सारांश",
      summaryHint:
        "ये विवरण आपके संदेश और स्थान से भरे गए हैं। कृपया जाँच लें या बदलने के लिए संपादित करें।",
      editDetails: "विवरण बदलें",
      doneEditing: "संपादन पूर्ण",
      grievanceTitle: "शिकायत का शीर्षक",
      category: "श्रेणी और विभाग",
      taluka: "तालुका",
      districtLabel: "नांदेड जिला",
      location: "स्थान",
      detect: "GPS से स्थान खोजें",
      selectTaluka: "अपनी तालुका चुनें",
      address: "इलाका / पहचान चिह्न",
      confirmLocation: "मैं पुष्टि करता/करती हूँ कि शिकायत और स्थान का विवरण सही है।",
      evidence: "सहायक फोटो (वैकल्पिक)",
      takePhoto: "कैमरे से फोटो लें",
      uploadPhoto: "फोटो अपलोड करें",
      evaluate: "उत्तर जाँचें",
      review: "समीक्षा और पुष्टि करें",
      placeholder: "अपनी समस्या लिखें या बोलें...",
      disclaimer: "आपकी स्पष्ट पुष्टि के बाद ही शिकायत जमा होगी।",
      listeningSpeak: "सुन रहा हूँ — कृपया बोलें...",
      listeningAuto: "रिकॉर्डिंग चालू — रुकने पर अपने आप बंद हो जाएगी",
      transcribing: "आपकी आवाज़ को टेक्स्ट में बदला जा रहा है...",
      voiceConsentPrompt:
        "क्या आप आवाज़ रिकॉर्ड और ट्रांसक्राइब करने की अनुमति देते हैं? टेक्स्ट संपादन योग्य रहेगा और अपने आप जमा नहीं होगा।",
      voiceConsentAllow: "अनुमति दें और बोलना शुरू करें",
      enablePermissions: "स्थान और कैमरा चालू करें",
    },
    mr: {
      title: "साथी सहाय्यक",
      subtitle: "तुमचा तक्रार सहाय्यक",
      space: "तुमची जागा",
      current: "सध्याचे संभाषण",
      complaints: "माझ्या तक्रारी",
      drafts: "जतन केलेले मसुदे",
      summaryTitle: "आपोआप भरलेला तक्रार सारांश",
      summaryHint:
        "हे तपशील तुमच्या संदेश आणि स्थानावरून भरले आहेत. कृपया तपासा किंवा बदलण्यासाठी संपादित करा.",
      editDetails: "तपशील बदला",
      doneEditing: "संपादन पूर्ण",
      grievanceTitle: "तक्रारीचे शीर्षक",
      category: "श्रेणी आणि विभाग",
      taluka: "तालुका",
      districtLabel: "नांदेड जिल्हा",
      location: "स्थान",
      detect: "GPS स्थान शोधा",
      selectTaluka: "तुमचा तालुका निवडा",
      address: "परिसर / खूण",
      confirmLocation: "तक्रार आणि स्थानाचे तपशील बरोबर असल्याची मी पुष्टी करतो/करते.",
      evidence: "पूरक फोटो (ऐच्छिक)",
      takePhoto: "कॅमेराने फोटो घ्या",
      uploadPhoto: "फोटो अपलोड करा",
      evaluate: "उत्तरे तपासा",
      review: "पुनरावलोकन आणि पुष्टी करा",
      placeholder: "तुमची समस्या लिहा किंवा बोला...",
      disclaimer: "तुमच्या स्पष्ट पुष्टीनंतरच तक्रार जमा केली जाईल.",
      listeningSpeak: "ऐकत आहे — कृपया बोला...",
      listeningAuto: "रेकॉर्डिंग सुरू — थांबल्यावर आपोआप बंद होईल",
      transcribing: "तुमचा आवाज मजकुरात रूपांतरित होत आहे...",
      voiceConsentPrompt:
        "आवाज रेकॉर्ड आणि ट्रान्सक्राइब करण्याची परवानगी देता का? मजकूर संपादित करता येईल आणि आपोआप जमा होणार नाही.",
      voiceConsentAllow: "परवानगी द्या आणि बोला",
      enablePermissions: "स्थान आणि कॅमेरा सुरू करा",
    },
  }[language];

  const [messages, setMessages] = useState<Message[]>([
    { id: 1, sender: "assistant", text: t("saathiWelcome"), language },
  ]);
  const [input, setInput] = useState("");
  const [isRecording, setIsRecording] = useState(false);
  const [speechDetected, setSpeechDetected] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [waveformLevels, setWaveformLevels] = useState<number[]>(IDLE_WAVEFORM);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [voiceConsentGranted, setVoiceConsentGranted] = useState(false);
  const [showVoiceConsentBar, setShowVoiceConsentBar] = useState(false);
  const [voiceDetectedLanguage, setVoiceDetectedLanguage] = useState<Language | null>(null);
  const [isEditingDetails, setIsEditingDetails] = useState(false);
  const activeResponseLanguage: Language = voiceDetectedLanguage ?? language;

  const [permissions, setPermissions] = useState<CitizenPermissionsSnapshot>(() =>
    getCitizenPermissionsSnapshot(),
  );

  const [schema, setSchema] = useState<PolicyIntakeSchemaResponse | null>(null);
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [evaluation, setEvaluation] = useState<PolicyEvaluateResponse | null>(null);
  const [loadingSchema, setLoadingSchema] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [error, setError] = useState("");

  const [grievances, setGrievances] = useState<CitizenGrievanceSummary[]>([]);
  const [grievancesLoading, setGrievancesLoading] = useState(false);
  const [grievancesError, setGrievancesError] = useState("");
  const [selectedGrievance, setSelectedGrievance] =
    useState<CitizenGrievanceDetail | null>(null);
  const [timeline, setTimeline] = useState<CitizenTimelineEvent[]>([]);
  const [aiGuidance, setAiGuidance] =
    useState<CitizenAIResolutionGuidance | null>(null);
  const [aiGuidanceLoading, setAiGuidanceLoading] = useState(false);
  const [aiGuidanceError, setAiGuidanceError] = useState("");
  const [aiGuidanceNonce, setAiGuidanceNonce] = useState(0);
  const [resolutionSpeechText, setResolutionSpeechText] =
    useState<CitizenResolutionSpeechText | null>(null);

  const selectedResolutionGrievanceId = selectedGrievance?.resolution
    ? selectedGrievance.grievance_id
    : "";
  const selectedResolutionId = selectedGrievance?.resolution?.resolution_id ?? "";

  useEffect(() => {
    let cancelled = false;
    const loadSpeechText = async () => {
      if (!selectedResolutionGrievanceId || !selectedResolutionId) {
        setResolutionSpeechText(null);
        return;
      }
      try {
        const res = await citizenApi.getResolutionSpeechText(selectedResolutionGrievanceId);
        if (!cancelled) setResolutionSpeechText(res.data);
      } catch {
        if (!cancelled) setResolutionSpeechText(null);
      }
    };
    void Promise.resolve().then(loadSpeechText);
    return () => {
      cancelled = true;
    };
  }, [selectedResolutionGrievanceId, selectedResolutionId]);

  const activeGuidanceGrievanceId =
    selectedGrievance?.grievance_id ||
    (form.step === "receipt" ? form.state.receipt?.grievanceId : undefined) ||
    "";

  useEffect(() => {
    let cancelled = false;
    const loadGuidance = async () => {
      if (!activeGuidanceGrievanceId) {
        setAiGuidance(null);
        setAiGuidanceLoading(false);
        setAiGuidanceError("");
        return;
      }

      setAiGuidance(null);
      setAiGuidanceError("");
      setAiGuidanceLoading(true);
      try {
        const response = await citizenApi.getResolutionGuidance(
          activeGuidanceGrievanceId,
        );
        if (!cancelled) setAiGuidance(response.data);
      } catch {
        if (!cancelled) {
          setAiGuidance(null);
          setAiGuidanceError("Unable to load AI resolution analysis right now.");
        }
      } finally {
        if (!cancelled) setAiGuidanceLoading(false);
      }
    };
    void Promise.resolve().then(loadGuidance);
    return () => {
      cancelled = true;
    };
  }, [activeGuidanceGrievanceId, aiGuidanceNonce]);
  const [detailLoading, setDetailLoading] = useState(false);

  const recorderRef = useRef<ChatAutoVoiceRecorder | null>(null);
  const cameraInputRef = useRef<HTMLInputElement | null>(null);
  const uploadInputRef = useRef<HTMLInputElement | null>(null);
  const schemaKeyRef = useRef<string>("");

  const activeCategoryId = form.state.aiDraft?.categoryId ?? "";
  const activeTalukaName = form.state.location.talukaName;

  useEffect(() => {
    return subscribeCitizenPermissions(setPermissions);
  }, []);

  useEffect(() => {
    return () => {
      recorderRef.current?.cancel();
    };
  }, []);

  const addAssistantMessage = useCallback(
    (
      text: string,
      messageLanguage?: "en" | "hi" | "mr",
      speechSource?: CitizenSpeechSource,
    ) => {
      setMessages((current) => [
        ...current,
        {
          id: Date.now() + Math.floor(Math.random() * 1000),
          sender: "assistant",
          text,
          language: messageLanguage,
          speechSource,
        },
      ]);
    },
    [],
  );

  const loadMyGrievances = useCallback(async () => {
    setGrievancesLoading(true);
    setGrievancesError("");
    try {
      const response = await citizenApi.getMyGrievances({ page: 1, page_size: 50 });
      setGrievances(response.data.items);
    } catch {
      setGrievancesError("Unable to load your grievances. Please retry.");
    } finally {
      setGrievancesLoading(false);
    }
  }, []);

  useEffect(() => {
    void Promise.resolve().then(loadMyGrievances);
  }, [loadMyGrievances]);

  // Automatically load E01 policy intake questions whenever category + taluka are resolved.
  useEffect(() => {
    if (!form.state.description || !activeCategoryId || !activeTalukaName) {
      return;
    }
    const key = `${activeCategoryId}::${activeTalukaName}`;
    if (schemaKeyRef.current === key) return;
    schemaKeyRef.current = key;

    let cancelled = false;
    void Promise.resolve().then(async () => {
      setLoadingSchema(true);
      setSchema(null);
      setAnswers({});
      setEvaluation(null);
      try {
        const response = await citizenApi.getPolicyIntakeSchema(
          activeCategoryId,
          activeTalukaName,
        );
        if (cancelled) return;
        setSchema(response.data);
      } catch {
        if (!cancelled) {
          setSchema(null);
        }
      } finally {
        if (!cancelled) setLoadingSchema(false);
      }
    });

    return () => {
      cancelled = true;
    };
  }, [form.state.description, activeCategoryId, activeTalukaName]);

  const openGrievance = async (id: string) => {
    setDetailLoading(true);
    setSelectedGrievance(null);
    setTimeline([]);
    try {
      const [detailResponse, timelineResponse] = await Promise.all([
        citizenApi.getGrievance(id),
        citizenApi.getTimeline(id, { page: 1, page_size: 50 }),
      ]);
      setSelectedGrievance(detailResponse.data);
      setTimeline(timelineResponse.data.items);
    } catch {
      setGrievancesError("Unable to load grievance details. Please retry.");
    } finally {
      setDetailLoading(false);
    }
  };

  const beginVoiceRecording = async () => {
    setError("");
    setShowVoiceConsentBar(false);
    setRecordingSeconds(0);
    setSpeechDetected(false);
    setWaveformLevels(IDLE_WAVEFORM);

    const recorder = new ChatAutoVoiceRecorder();
    recorderRef.current = recorder;

    try {
      await recorder.start({
        onLevels: (levels) => setWaveformLevels(levels),
        onTick: (seconds, spoke) => {
          setRecordingSeconds(seconds);
          setSpeechDetected(spoke);
        },
        onError: (msg) => {
          setIsRecording(false);
          setVoiceBusy(false);
          setWaveformLevels(IDLE_WAVEFORM);
          setError(msg);
        },
        onComplete: (result) => {
          setIsRecording(false);
          setWaveformLevels(IDLE_WAVEFORM);
          recorderRef.current = null;

          if (result.stopReason === "no_speech" || result.wavBlob.size === 0) {
            setError(
              "No speech was detected. Tap the microphone and speak clearly, or type your problem.",
            );
            return;
          }

          if (result.wavBlob.size > 2 * 1024 * 1024) {
            setError(
              "Recording exceeded the 2 MiB audio limit. Please record a shorter segment.",
            );
            return;
          }

          setVoiceBusy(true);
          setError("");
          const formData = new FormData();
          formData.append("file", result.wavBlob, "saathi-recording.wav");

          void citizenApi
            .transcribeSpeech(formData, "auto", true)
            .then((response) => {
              const data = response.data as {
                complaint_text: string | null;
                suggested_title?: string | null;
                language?: string | null;
                language_probability?: number | null;
                language_fallback_used?: boolean;
                fallback?: string | null;
                uncertainty?: string | null;
              };
              const transcript = data.complaint_text?.trim() || "";
              if (!transcript) {
                if (
                  data.fallback === "text_or_retry" ||
                  data.uncertainty === "unavailable"
                ) {
                  setError(
                    "Speech transcription service is currently unavailable. Please type your complaint or retry.",
                  );
                } else {
                  setError("Could not clearly hear speech. Please try speaking again.");
                }
                return;
              }

              // Append cleanly so citizens can record multiple segments for longer grievances.
              setInput((prev) =>
                prev.trim() ? `${prev.trim()} ${transcript}` : transcript,
              );
              const detectedLangCode = normalizeDetectedVoiceLanguage(data.language);
              if (detectedLangCode) {
                setVoiceDetectedLanguage(detectedLangCode);
                form.setOriginalLanguage(detectedLangCode);
              }
              const confirmation = buildVoiceCapturedConfirmation({
                detectedLanguage: data.language,
                languageProbability: data.language_probability,
                languageFallbackUsed: data.language_fallback_used,
                preferredLanguage: activeResponseLanguage,
                stopReason: result.stopReason,
              });
              addAssistantMessage(
                confirmation.text,
                confirmation.language,
                {
                  kind: "ui_message",
                  messageKey: confirmation.messageKey,
                  language: confirmation.language,
                },
              );
            })
            .catch(() => {
              setError("Voice transcription failed. Please retry or type your complaint.");
            })
            .finally(() => {
              setVoiceBusy(false);
            });
        },
      });

      setIsRecording(true);
    } catch (err) {
      recorderRef.current = null;
      const msg =
        err instanceof Error && err.message.includes("not supported")
          ? err.message
          : "Microphone permission denied or unavailable. Please allow mic access in your browser.";
      setError(msg);
    }
  };

  const handleMicButtonClick = () => {
    if (voiceBusy) return;

    if (isRecording) {
      recorderRef.current?.stop("manual");
      return;
    }

    if (!voiceConsentGranted) {
      setShowVoiceConsentBar(true);
      return;
    }

    void beginVoiceRecording();
  };

  const cancelVoiceRecording = () => {
    recorderRef.current?.cancel();
    recorderRef.current = null;
    setIsRecording(false);
    setSpeechDetected(false);
    setRecordingSeconds(0);
    setWaveformLevels(IDLE_WAVEFORM);
  };

  const sendMessage = async () => {
    const text = input.trim();
    if (!text) return;

    setMessages((current) => [
      ...current,
      { id: Date.now(), sender: "citizen", text },
    ]);
    setInput("");
    setError("");

    // Existing grievance tracking must never enter new-grievance intake.
    const respLang = activeResponseLanguage;
    const respCopy = translations[respLang];
    const trackingMatch = text.match(
      /\btrack(?:\s+my\s+grievance)?\s*[:#-]?\s*([A-Za-z0-9-]{5,})/i,
    );

    if (trackingMatch) {
      const trackingNumber = trackingMatch[1];
      try {
        addAssistantMessage(respCopy.chatTrackingLoading, respLang, {
          kind: "ui_message",
          messageKey: "chat_tracking_loading",
          language: respLang,
        });
        const detailResponse = await citizenApi.trackGrievance(trackingNumber);
        const grievance = detailResponse.data;
        const timelineResponse = await citizenApi.getTimeline(
          grievance.grievance_id,
          { page: 1, page_size: 50 },
        );
        setSelectedGrievance(grievance);
        setTimeline(timelineResponse.data.items);
        const gLang = grievance.original_language ?? respLang;
        const gCopy = translations[gLang];
        addAssistantMessage(
          gCopy.chatTrackingStatus
            .replace("{tracking}", grievance.tracking_number)
            .replace("{status}", localizeStatusLabel(grievance.status, gLang))
            .replace("{department}", grievance.department_name),
          gLang,
        );
      } catch {
        addAssistantMessage(respCopy.chatTrackingNotFound, respLang, {
          kind: "ui_message",
          messageKey: "chat_tracking_not_found",
          language: respLang,
        });
      }
      return;
    }

    form.setDescription(text);

    if (text.length < 20) {
      addAssistantMessage(respCopy.chatMoreDetail, respLang, {
        kind: "ui_message",
        messageKey: "chat_more_detail",
        language: respLang,
      });
      return;
    }

    addAssistantMessage(respCopy.chatAnalyzing, respLang, {
      kind: "ui_message",
      messageKey: "chat_analyzing",
      language: respLang,
    });
    const outcome = await form.analyzeWithAi(text, respLang);

    if (outcome.title || outcome.categoryName || outcome.talukaName) {
      const summaryText = buildDraftSummaryDisplayText({
        language: respLang,
        title: outcome.title,
        categoryId: outcome.categoryId,
        categoryName: outcome.categoryName,
        subcategory: outcome.subcategory,
        departmentName: outcome.departmentName,
        talukaName: outcome.talukaName,
        locationDescription: outcome.locationDescription,
        clarificationQuestion: outcome.clarificationQuestions[0],
      });
      const safeDraftSpeechSource: CitizenSpeechSource | undefined =
        outcome.categoryId && !isSensitiveDraftCategory(outcome.categoryId)
          ? {
              kind: "draft_summary",
              categoryId: outcome.categoryId,
              talukaName: outcome.talukaName ?? null,
              language: respLang,
            }
          : undefined;
      addAssistantMessage(
        summaryText,
        outcome.clarificationQuestions.length > 0 ? undefined : respLang,
        safeDraftSpeechSource,
      );
    } else if (outcome.errorMessage) {
      addAssistantMessage(respCopy.chatPreparedFallback, respLang, {
        kind: "ui_message",
        messageKey: "chat_prepared_fallback",
        language: respLang,
      });
    }

    // Show clean summary view when all key fields were auto-filled; open editor if anything is missing.
    const needsManualFill = !outcome.categoryId || !outcome.talukaName;
    setIsEditingDetails(needsManualFill);
  };

  const evaluateAnswers = async () => {
    if (!schema || !activeCategoryId || !activeTalukaName) return;
    setEvaluating(true);
    setError("");
    try {
      const response = await citizenApi.evaluatePolicy({
        category_id: activeCategoryId,
        taluka_name: activeTalukaName,
        answers,
      });
      setEvaluation(response.data);
      const respLang = activeResponseLanguage;
      const respCopy = translations[respLang];
      if (
        response.data.missing_fields.length > 0 ||
        response.data.invalid_fields.length > 0
      ) {
        addAssistantMessage(respCopy.chatPolicyInvalid, respLang, {
          kind: "ui_message",
          messageKey: "chat_policy_invalid",
          language: respLang,
        });
      } else {
        addAssistantMessage(respCopy.chatPolicyPassed, respLang, {
          kind: "ui_message",
          messageKey: "chat_policy_passed",
          language: respLang,
        });
      }
    } catch {
      setError("Policy evaluation failed. Please try again.");
    } finally {
      setEvaluating(false);
    }
  };

  const hasPolicyQuestions = Boolean(schema && schema.fields.length > 0);
  const policyReady =
    !hasPolicyQuestions ||
    (Boolean(evaluation) &&
      evaluation!.missing_fields.length === 0 &&
      evaluation!.invalid_fields.length === 0);

  const canProceedToReview =
    Boolean(form.state.title.trim().length >= 5) &&
    Boolean(activeCategoryId) &&
    Boolean(activeTalukaName) &&
    form.state.location.confirmed &&
    policyReady &&
    !form.analyzing &&
    !loadingSchema;

  const handleContinueToReview = () => {
    if (schema && schema.fields.length > 0) {
      form.setPolicyContext(schema.policy_revision, answers);
    }
    form.continueToReview();
  };

  const localizedDraft = form.state.aiDraft
    ? getLocalizedCategoryLabel(
        form.state.aiDraft.categoryId,
        form.state.aiDraft.category,
        form.state.aiDraft.subcategory,
        language,
      )
    : null;

  const formattedVoiceTimer = `00:${String(recordingSeconds).padStart(2, "0")} / 00:${CHAT_VOICE_MAX_SECONDS}`;
  const showPermissionBanner =
    permissions.locationStatus === "denied" ||
    permissions.cameraStatus === "denied";

  return (
    <main className="saathi-workspace">
      <aside className="saathi-sidebar">
        <div className="saathi-brand">
          <div className="saathi-brand-icon">
            <MessageCircle size={22} />
          </div>
          <div>
            <h2>Nyay Saathi</h2>
            <span>Citizen Assistance</span>
          </div>
        </div>

        <button
          type="button"
          className="saathi-new-chat"
          onClick={() => window.location.reload()}
        >
          <Plus size={18} /> New Conversation
        </button>

        <div className="saathi-sidebar-section">
          <span className="saathi-section-label">{copy.space}</span>
          <div className="saathi-sidebar-item active">
            <MessageCircle size={17} /> {copy.current}
          </div>
          <button
            type="button"
            className="saathi-sidebar-item"
            onClick={() => {
              setSelectedGrievance(null);
              void loadMyGrievances();
            }}
          >
            <FileText size={17} /> {copy.complaints} ({grievances.length})
          </button>

          <div className="saathi-grievance-list">
            {grievancesLoading && (
              <p className="saathi-muted">Loading complaints...</p>
            )}
            {grievancesError && <p className="saathi-error">{grievancesError}</p>}
            {!grievancesLoading && grievances.length === 0 && (
              <p className="saathi-muted">No submitted grievances yet.</p>
            )}
            {grievances.map((item) => (
              <button
                type="button"
                key={item.grievance_id}
                className={`saathi-grievance-item ${
                  selectedGrievance?.grievance_id === item.grievance_id
                    ? "selected"
                    : ""
                }`}
                onClick={() => void openGrievance(item.grievance_id)}
              >
                <strong>{item.title}</strong>
                <span>{item.tracking_number}</span>
                <small>{item.status.replaceAll("_", " ")}</small>
              </button>
            ))}
          </div>
          <div className="saathi-sidebar-item">
            <Clock3 size={17} /> {copy.drafts}
          </div>
        </div>

        <div className="saathi-sidebar-footer">
          <div className="saathi-status-dot" />
          <span>Citizen assistance</span>
        </div>
      </aside>

      <section className="saathi-main">
        <header className="saathi-header">
          <div>
            <h1>{copy.title}</h1>
            <p>{copy.subtitle}</p>
          </div>
          <div className="saathi-header-controls">
            <div className="saathi-permission-pills">
              {permissions.cachedLocation?.talukaName ? (
                <span className="saathi-pill granted">
                  <MapPin size={13} /> {permissions.cachedLocation.talukaName}
                </span>
              ) : permissions.locationStatus === "requesting" ? (
                <span className="saathi-pill pending">
                  <LoaderCircle size={13} className="saathi-spin" /> Detecting GPS...
                </span>
              ) : null}
              {permissions.cameraStatus === "granted" && (
                <span className="saathi-pill granted">
                  <Camera size={13} /> Camera ready
                </span>
              )}
              {showPermissionBanner && (
                <button
                  type="button"
                  className="saathi-pill action"
                  onClick={() =>
                    void requestCitizenDevicePermissions(language, { force: true })
                  }
                >
                  <MapPin size={13} /> {copy.enablePermissions}
                </button>
              )}
            </div>
            <select
              className="saathi-language"
              aria-label="Select language"
              value={language}
              onChange={(event) => {
                const next = event.target.value as "en" | "hi" | "mr";
                setVoiceDetectedLanguage(null);
                form.setOriginalLanguage(null);
                setLanguage(next);
              }}
            >
              <option value="en">English</option>
              <option value="hi">हिन्दी</option>
              <option value="mr">मराठी</option>
            </select>
          </div>
        </header>

        <div className="saathi-conversation">
          <div className="saathi-messages">
            {messages.map((message) => {
              const isWelcome = message.id === 1;
              const displayText = isWelcome ? t("saathiWelcome") : message.text;
              const displayLanguage = isWelcome ? language : message.language;
              return (
                <div
                  key={message.id}
                  className={`saathi-message ${message.sender}`}
                >
                  {message.sender === "assistant" && (
                    <span className="saathi-avatar">S</span>
                  )}
                  <div className="saathi-bubble">
                    <div>{displayText}</div>
                    {message.sender === "assistant" && (
                      <div style={{ marginTop: 6 }}>
                        <SpeakButton
                          compact
                          language={displayLanguage}
                          preferredLanguage={displayLanguage ?? language}
                          speechSource={
                            isWelcome
                              ? {
                                  kind: "ui_message",
                                  messageKey: "saathi_welcome",
                                  language,
                                }
                              : message.speechSource
                          }
                          text={displayText}
                        />
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          {(detailLoading || selectedGrievance) && (
            <section className="saathi-workflow-card saathi-grievance-detail">
              {detailLoading && <p>Loading grievance details...</p>}

              {selectedGrievance && (
                <>
                  <h3>{selectedGrievance.title}</h3>
                  <p>
                    <strong>Tracking number:</strong>{" "}
                    {selectedGrievance.tracking_number}
                  </p>
                  <p>
                    <strong>Status:</strong>{" "}
                    {selectedGrievance.status.replaceAll("_", " ")}
                  </p>
                  <p>
                    <strong>Department:</strong>{" "}
                    {selectedGrievance.department_name}
                  </p>
                  <p>
                    <strong>Taluka:</strong> {selectedGrievance.taluka_name}
                  </p>
                  <p>
                    <strong>Priority:</strong> {selectedGrievance.priority}
                  </p>
                  <p>
                    <strong>Submitted:</strong>{" "}
                    {new Date(selectedGrievance.submitted_at).toLocaleString()}
                  </p>
                  <p>{selectedGrievance.description}</p>

                  {selectedGrievance.resolution?.public_resolution_summary && (
                    <div
                      style={{
                        margin: "14px 0",
                        padding: "12px 14px",
                        borderRadius: 10,
                        background: "#ecfdf5",
                        border: "1px solid #a7f3d0",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          flexWrap: "wrap",
                          gap: 8,
                          marginBottom: 6,
                        }}
                      >
                        <strong style={{ color: "#065f46" }}>
                          Official Officer Resolution
                        </strong>
                        <SpeakButton
                          compact
                          showVoiceSelector
                          language={resolutionSpeechText?.playback_language}
                          preferredLanguage={selectedGrievance.original_language}
                          speechSource={
                            !selectedGrievance.is_sensitive &&
                            !selectedGrievance.identity_hiding
                              ? {
                                  kind: "resolution_summary",
                                  grievanceId: selectedGrievance.grievance_id,
                                  language: selectedGrievance.original_language,
                                }
                              : undefined
                          }
                          text={
                            resolutionSpeechText?.playback_text ??
                            selectedGrievance.resolution.public_resolution_summary
                          }
                        />
                      </div>
                      <p style={{ margin: 0, color: "#064e3b" }}>
                        {selectedGrievance.resolution.public_resolution_summary}
                      </p>
                      {resolutionSpeechText?.translated && (
                        <small style={{ display: "block", marginTop: 6, color: "#065f46", fontSize: "0.75rem" }}>
                          Voice playback translated to {resolutionSpeechText.playback_language} ({resolutionSpeechText.translation_provider}). Official text above is unchanged.
                        </small>
                      )}
                    </div>
                  )}

                  <AIResolutionGuidanceCard
                    guidance={aiGuidance}
                    loading={aiGuidanceLoading}
                    error={aiGuidanceError}
                    grievanceLanguage={selectedGrievance.original_language}
                    onRefresh={() => setAiGuidanceNonce((n) => n + 1)}
                  />

                  <h4>Grievance timeline</h4>
                  {timeline.length === 0 && <p>No timeline events available.</p>}
                  {timeline.map((event) => (
                    <div className="saathi-timeline-event" key={event.event_id}>
                      <strong>{event.event_type.replaceAll("_", " ")}</strong>
                      <span>{event.new_status.replaceAll("_", " ")}</span>
                      <small>
                        {new Date(event.occurred_at).toLocaleString()}
                      </small>
                    </div>
                  ))}
                </>
              )}
            </section>
          )}

          {form.step === "review" && (
            <section className="saathi-workflow-card">
              <ReviewConfirmScreen
                state={form.state}
                errors={form.errors}
                submitting={form.submitting}
                onConfirmChange={form.setFinalConfirmed}
                onEditBack={() => {
                  form.setStep("form");
                  setIsEditingDetails(true);
                }}
                onSubmit={() => {
                  void form.submitGrievance(activeResponseLanguage).then((receipt) => {
                    if (!receipt) return;
                    const confirmLang = receipt.originalLanguage ?? activeResponseLanguage;
                    const confirmation = buildSubmissionConfirmationText({
                      language: confirmLang,
                      trackingNumber: receipt.trackingNumber,
                      status: receipt.status,
                      departmentName: receipt.departmentName,
                      slaDays: receipt.slaDays,
                    });
                    addAssistantMessage(
                      confirmation.text,
                      confirmation.language,
                      !receipt.isSensitive
                        ? {
                            kind: "submission_confirmation",
                            grievanceId: receipt.grievanceId,
                            language: confirmation.language,
                          }
                        : undefined,
                    );
                  });
                }}
              />
              {form.draftRestored && (
                <div
                  role="status"
                  style={{
                    marginTop: 12,
                    padding: "10px 14px",
                    borderRadius: 10,
                    background: "#eff6ff",
                    border: "1px solid #bfdbfe",
                    color: "#1e40af",
                    fontSize: 13,
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 10,
                  }}
                >
                  <span>
                    Saved draft resumed automatically with the same submission key (zero duplicates).
                  </span>
                  <button
                    type="button"
                    onClick={form.dismissDraftRestored}
                    style={{
                      background: "transparent",
                      border: "none",
                      color: "#1e40af",
                      fontWeight: 600,
                      cursor: "pointer",
                    }}
                  >
                    Dismiss
                  </button>
                </div>
              )}
              {(!form.isOnline || form.pendingOfflineSubmit) && (
                <div
                  role="status"
                  style={{
                    marginTop: 12,
                    padding: "12px 14px",
                    borderRadius: 10,
                    background: "#fffbeb",
                    border: "1px solid #fde68a",
                    color: "#92400e",
                    fontSize: 13,
                  }}
                >
                  <strong>
                    {!form.isOnline
                      ? "Offline — Submission Queued:"
                      : "Reconnected — Retrying Queued Submission:"}
                  </strong>{" "}
                  Your grievance is saved locally and will automatically submit once internet is back, creating exactly one tracking number.
                </div>
              )}
              {form.submitError && (
                <p className="saathi-error" role="alert">
                  {form.submitError}
                </p>
              )}
            </section>
          )}

          {form.step === "receipt" && form.state.receipt && (
            <section className="saathi-workflow-card">
              <SubmissionReceiptScreen
                state={form.state}
                onReset={() => {
                  form.resetAll();
                  setVoiceDetectedLanguage(null);
                  schemaKeyRef.current = "";
                  setSchema(null);
                  setAnswers({});
                  setEvaluation(null);
                  setIsEditingDetails(false);
                  void loadMyGrievances();
                }}
              />
              <AIResolutionGuidanceCard
                guidance={aiGuidance}
                loading={aiGuidanceLoading}
                error={aiGuidanceError}
                grievanceLanguage={
                  form.state.receipt.originalLanguage ?? activeResponseLanguage
                }
                onRefresh={() => setAiGuidanceNonce((n) => n + 1)}
              />
            </section>
          )}

          {form.step === "form" && form.state.description && (
            <section className="saathi-workflow-card saathi-summary-card">
              <div className="saathi-card-header">
                <div>
                  <div className="saathi-card-kicker">
                    <Sparkles size={14} /> AI-assisted draft
                  </div>
                  <h3>{copy.summaryTitle}</h3>
                  <p className="saathi-card-subtitle">{copy.summaryHint}</p>
                </div>
                <button
                  type="button"
                  className="saathi-secondary-action"
                  onClick={() => setIsEditingDetails((prev) => !prev)}
                >
                  <Edit3 size={15} />
                  {isEditingDetails ? copy.doneEditing : copy.editDetails}
                </button>
              </div>

              {form.analyzing && (
                <div className="saathi-inline-status">
                  <LoaderCircle size={16} className="saathi-spin" />
                  <span>Understanding your complaint and identifying category & location...</span>
                </div>
              )}

              {form.aiError && (
                <p className="saathi-warn-notice" role="status">
                  {form.aiError}
                </p>
              )}

              {!isEditingDetails ? (
                <div className="saathi-summary-grid">
                  <div className="saathi-summary-item full">
                    <span className="saathi-summary-label">{copy.grievanceTitle}</span>
                    <strong>{form.state.title || "—"}</strong>
                  </div>
                  <div className="saathi-summary-item">
                    <span className="saathi-summary-label">{copy.category}</span>
                    <strong>
                      {localizedDraft
                        ? `${localizedDraft.category} — ${localizedDraft.subcategory}`
                        : "Not classified yet (click Edit)"}
                    </strong>
                    {form.state.aiDraft?.departmentName && (
                      <small>
                        Department: {form.state.aiDraft.departmentName}
                        {form.state.aiDraft.slaDays
                          ? ` • SLA: ${form.state.aiDraft.slaDays} days`
                          : ""}
                      </small>
                    )}
                  </div>
                  <div className="saathi-summary-item">
                    <span className="saathi-summary-label">{copy.location}</span>
                    <strong>
                      {activeTalukaName
                        ? `${activeTalukaName}, ${copy.districtLabel}`
                        : "Select taluka (click Edit)"}
                    </strong>
                    {form.state.location.locationDescription && (
                      <small>{form.state.location.locationDescription}</small>
                    )}
                  </div>
                </div>
              ) : (
                <div className="saathi-edit-panel">
                  <label htmlFor="saathi-title">{copy.grievanceTitle}</label>
                  <input
                    id="saathi-title"
                    value={form.state.title}
                    onChange={(event) => form.setTitle(event.target.value)}
                    placeholder="Short title of your complaint"
                  />

                  <label htmlFor="saathi-category">{copy.category}</label>
                  <select
                    id="saathi-category"
                    value={activeCategoryId}
                    onChange={(event) => {
                      const nextCat = event.target.value;
                      schemaKeyRef.current = "";
                      setSchema(null);
                      setEvaluation(null);
                      void form.selectCategory(nextCat);
                    }}
                  >
                    <option value="">Select category</option>
                    {form.categories.map((category) => {
                      const loc = getLocalizedCategoryLabel(
                        category.category_id,
                        category.category,
                        category.subcategory,
                        language,
                      );
                      return (
                        <option
                          key={category.category_id}
                          value={category.category_id}
                        >
                          {loc.category} — {loc.subcategory}
                        </option>
                      );
                    })}
                  </select>

                  <div className="saathi-location-edit-row">
                    <div style={{ flex: 1 }}>
                      <label htmlFor="saathi-taluka">{copy.taluka}</label>
                      <select
                        id="saathi-taluka"
                        value={activeTalukaName}
                        onChange={(event) => {
                          schemaKeyRef.current = "";
                          setSchema(null);
                          setEvaluation(null);
                          form.setTalukaName(event.target.value);
                        }}
                      >
                        <option value="">{copy.selectTaluka}</option>
                        {form.talukaOptions.map((taluka) => (
                          <option key={taluka} value={taluka}>
                            {taluka}
                          </option>
                        ))}
                      </select>
                    </div>
                    <button
                      type="button"
                      className="saathi-secondary-action saathi-gps-btn"
                      onClick={form.detectGpsLocation}
                      disabled={form.state.location.status === "locating"}
                    >
                      <MapPin size={15} />
                      {form.state.location.status === "locating"
                        ? "Locating..."
                        : copy.detect}
                    </button>
                  </div>

                  {form.state.location.message && (
                    <p className="saathi-helper-note">
                      {form.state.location.message}
                    </p>
                  )}

                  <label htmlFor="saathi-location-description">
                    {copy.address}
                  </label>
                  <input
                    id="saathi-location-description"
                    value={form.state.location.locationDescription}
                    onChange={(event) =>
                      form.setLocationDescription(event.target.value)
                    }
                    placeholder="Locality, street, or nearby landmark"
                  />
                </div>
              )}

              <div className="saathi-evidence-block">
                <div className="saathi-evidence-header">
                  <span className="saathi-summary-label">{copy.evidence}</span>
                  <div className="saathi-evidence-actions">
                    <button
                      type="button"
                      className="saathi-secondary-action"
                      onClick={() => cameraInputRef.current?.click()}
                    >
                      <Camera size={15} /> {copy.takePhoto}
                    </button>
                    <button
                      type="button"
                      className="saathi-secondary-action"
                      onClick={() => uploadInputRef.current?.click()}
                    >
                      <ImagePlus size={15} /> {copy.uploadPhoto}
                    </button>
                  </div>
                </div>

                <input
                  ref={cameraInputRef}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  capture="environment"
                  hidden
                  onChange={(event) => {
                    const files = Array.from(event.target.files ?? []);
                    if (files.length > 0) form.addEvidenceFiles(files);
                    event.target.value = "";
                  }}
                />
                <input
                  ref={uploadInputRef}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  multiple
                  hidden
                  onChange={(event) => {
                    const files = Array.from(event.target.files ?? []);
                    if (files.length > 0) form.addEvidenceFiles(files);
                    event.target.value = "";
                  }}
                />

                {form.state.evidence.length > 0 && (
                  <div className="saathi-evidence-grid">
                    {form.state.evidence.map((item) => (
                      <div key={item.id} className="saathi-evidence-chip">
                        <img
                          src={item.previewUrl}
                          alt={item.name}
                          className="saathi-evidence-thumb"
                        />
                        <span>{item.name}</span>
                        <button
                          type="button"
                          aria-label={`Remove ${item.name}`}
                          onClick={() => form.removeEvidenceFile(item.id)}
                        >
                          <X size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {loadingSchema && (
                <div className="saathi-inline-status">
                  <LoaderCircle size={15} className="saathi-spin" />
                  <span>Checking department policy questions...</span>
                </div>
              )}

              {hasPolicyQuestions && schema && (
                <div className="saathi-policy-box">
                  <DynamicPolicyQuestions
                    fields={schema.fields}
                    answers={answers}
                    missingFields={evaluation?.missing_fields}
                    onChange={(fieldId, value) => {
                      setAnswers((current) => ({ ...current, [fieldId]: value }));
                      setEvaluation(null);
                    }}
                  />
                  <button
                    type="button"
                    className="saathi-secondary-action"
                    onClick={() => void evaluateAnswers()}
                    disabled={evaluating}
                  >
                    {evaluating ? (
                      <LoaderCircle size={15} className="saathi-spin" />
                    ) : (
                      <ShieldCheck size={15} />
                    )}
                    {copy.evaluate}
                  </button>
                  {evaluation && (
                    <p
                      role="status"
                      className={
                        policyReady ? "saathi-success-note" : "saathi-warn-notice"
                      }
                    >
                      {policyReady
                        ? "All policy questions passed validation."
                        : "Please complete the missing or invalid answers above."}
                    </p>
                  )}
                </div>
              )}

              <label className="saathi-confirm-check">
                <input
                  type="checkbox"
                  checked={form.state.location.confirmed}
                  onChange={(event) =>
                    form.setLocationConfirmed(event.target.checked)
                  }
                />
                <span>{copy.confirmLocation}</span>
              </label>

              {form.errors.title && (
                <p className="saathi-error">{form.errors.title}</p>
              )}
              {form.errors.category && (
                <p className="saathi-error">{form.errors.category}</p>
              )}
              {form.errors.location && (
                <p className="saathi-error">{form.errors.location}</p>
              )}

              <div className="saathi-card-footer">
                <button
                  type="button"
                  className="saathi-primary-action"
                  disabled={!canProceedToReview}
                  onClick={handleContinueToReview}
                >
                  <CheckCircle2 size={17} /> {copy.review}
                </button>
              </div>
            </section>
          )}

          {error && (
            <p className="saathi-error" role="alert">
              {error}
            </p>
          )}
        </div>

        <div className="saathi-composer-area">
          {showVoiceConsentBar && !voiceConsentGranted && (
            <div className="saathi-voice-consent-bar" role="region">
              <span>{copy.voiceConsentPrompt}</span>
              <div className="saathi-voice-consent-actions">
                <button
                  type="button"
                  className="saathi-primary-action compact"
                  onClick={() => {
                    setVoiceConsentGranted(true);
                    setShowVoiceConsentBar(false);
                    void beginVoiceRecording();
                  }}
                >
                  <Mic size={15} /> {copy.voiceConsentAllow}
                </button>
                <button
                  type="button"
                  className="saathi-secondary-action compact"
                  onClick={() => setShowVoiceConsentBar(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}

          {isRecording && (
            <div
              className="saathi-voice-visualizer"
              role="status"
              aria-live="polite"
            >
              <div className="saathi-voice-status-left">
                <span className="saathi-rec-pulse" aria-hidden="true" />
                <div>
                  <strong>
                    {speechDetected ? copy.listeningAuto : copy.listeningSpeak}
                  </strong>
                  <small>{formattedVoiceTimer}</small>
                </div>
              </div>

              <div className="saathi-waveform" aria-hidden="true">
                {waveformLevels.map((level, index) => (
                  <span
                    key={index}
                    className="saathi-wave-bar"
                    style={{
                      height: `${Math.round(Math.max(14, level * 100))}%`,
                    }}
                  />
                ))}
              </div>

              <div className="saathi-voice-controls">
                <button
                  type="button"
                  className="saathi-voice-stop-btn"
                  onClick={() => recorderRef.current?.stop("manual")}
                >
                  <Square size={13} /> Done
                </button>
                <button
                  type="button"
                  className="saathi-voice-cancel-btn"
                  aria-label="Cancel recording"
                  onClick={cancelVoiceRecording}
                >
                  <X size={15} />
                </button>
              </div>
            </div>
          )}

          {voiceBusy && !isRecording && (
            <div className="saathi-voice-busy-bar" role="status">
              <LoaderCircle size={16} className="saathi-spin" />
              <span>{copy.transcribing}</span>
            </div>
          )}

          <div className="saathi-composer">
            <button
              type="button"
              className="saathi-icon-button"
              aria-label="Take or attach photo"
              title="Attach photo"
              onClick={() => uploadInputRef.current?.click()}
            >
              <Camera size={20} />
            </button>

            <input
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void sendMessage();
                }
              }}
              placeholder={copy.placeholder}
            />

            <button
              type="button"
              className={`saathi-icon-button ${isRecording ? "recording" : ""}`}
              aria-label={isRecording ? "Stop recording" : "Start voice recording"}
              onClick={handleMicButtonClick}
              disabled={voiceBusy}
              title={isRecording ? "Stop recording" : "Speak your grievance"}
            >
              {voiceBusy ? (
                <LoaderCircle size={20} className="saathi-spin" />
              ) : (
                <Mic size={20} />
              )}
            </button>

            <button
              type="button"
              className="saathi-send-button"
              onClick={() => void sendMessage()}
              aria-label="Send message"
              disabled={!input.trim() || isRecording}
            >
              <Send size={19} />
            </button>
          </div>

          <p className="saathi-disclaimer">{copy.disclaimer}</p>
        </div>
      </section>
    </main>
  );
}
