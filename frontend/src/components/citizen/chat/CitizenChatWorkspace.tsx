import { useEffect, useState } from "react";
import {
  MessageCircle, Plus, Send, Paperclip, Mic,
  FileText, Clock3, ShieldCheck, LoaderCircle
} from "lucide-react";
import { citizenApi } from "../../../api/citizen";
import type {
  PolicyIntakeSchemaResponse,
  PolicyEvaluateResponse,
  CitizenGrievanceSummary,
  CitizenGrievanceDetail,
  CitizenTimelineEvent
} from "../../../api/citizen";
import { useSubmitGrievanceState } from "../submit/useSubmitGrievanceState";
import { useLanguage } from "../../../i18n/LanguageContext";
import DynamicPolicyQuestions from "./DynamicPolicyQuestions";
import ReviewConfirmScreen from "../submit/ReviewConfirmScreen";
import SubmissionReceiptScreen from "../submit/SubmissionReceiptScreen";
import "./citizen-chat.css";

type Message = {
  id: number;
  sender: "assistant" | "citizen";
  text: string;
};

export default function CitizenChatWorkspace() {
  const form = useSubmitGrievanceState();
  const { language, setLanguage } = useLanguage();
  const copy = {
    en: {
      welcome: "Hello! I am Saathi. Tell me about your problem and I will help you register a grievance.",
      title: "Saathi Assistant",
      subtitle: "Your grievance assistance companion",
      space: "YOUR SPACE",
      current: "Current conversation",
      complaints: "My complaints",
      drafts: "Saved drafts",
      location: "Location confirmation",
      detect: "Detect my location",
      selectTaluka: "Select your taluka",
      address: "Locality / address details",
      evidence: "Supporting evidence",
      policy: "Load policy questions",
      evaluate: "Evaluate answers",
      review: "Continue to review",
      placeholder: "Describe your problem...",
      disclaimer: "Your grievance is submitted only after your review and confirmation."
    },
    hi: {
      welcome: "नमस्ते! मैं साथी हूँ। अपनी समस्या बताइए, मैं शिकायत दर्ज करने में आपकी मदद करूँगा।",
      title: "साथी सहायक",
      subtitle: "आपका शिकायत सहायता साथी",
      space: "आपकी जगह",
      current: "वर्तमान बातचीत",
      complaints: "मेरी शिकायतें",
      drafts: "सहेजे गए ड्राफ्ट",
      location: "स्थान की पुष्टि",
      detect: "मेरा स्थान पता करें",
      selectTaluka: "अपनी तालुका चुनें",
      address: "इलाका / पते की जानकारी",
      evidence: "सहायक सबूत",
      policy: "नीति संबंधी प्रश्न लोड करें",
      evaluate: "उत्तर जाँचें",
      review: "समीक्षा जारी रखें",
      placeholder: "अपनी समस्या बताइए...",
      disclaimer: "आपकी पुष्टि के बाद ही शिकायत जमा होगी।"
    },
    mr: {
      welcome: "नमस्कार! मी साथी आहे. तुमची समस्या सांगा. तक्रार नोंदवण्यात मी मदत करेन.",
      title: "साथी सहाय्यक",
      subtitle: "तुमचा तक्रार सहाय्यक",
      space: "तुमची जागा",
      current: "सध्याचे संभाषण",
      complaints: "माझ्या तक्रारी",
      drafts: "जतन केलेले मसुदे",
      location: "स्थानाची पुष्टी",
      detect: "माझे स्थान शोधा",
      selectTaluka: "तुमची तालुका निवडा",
      address: "परिसर / पत्त्याची माहिती",
      evidence: "पूरक पुरावे",
      policy: "धोरण प्रश्न लोड करा",
      evaluate: "उत्तरे तपासा",
      review: "पुनरावलोकन सुरू ठेवा",
      placeholder: "तुमची समस्या सांगा...",
      disclaimer: "तुमच्या पुष्टीनंतरच तक्रार जमा केली जाईल."
    }
  }[language];

  const [messages, setMessages] = useState<Message[]>([
    {
      id: 1,
      sender: "assistant",
      text: copy.welcome
    }
  ]);

  const [input, setInput] = useState("");
  const [isRecording, setIsRecording] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [mediaRecorder, setMediaRecorder] = useState<MediaRecorder | null>(null);
  const [categoryId, setCategoryId] = useState("");
  const [talukaName, setTalukaName] = useState("");

  useEffect(() => {
    const suggestedCategory = form.state.aiDraft?.categoryId;
    if (suggestedCategory) {
      void Promise.resolve().then(() => setCategoryId(suggestedCategory));
    }
  }, [form.state.aiDraft?.categoryId]);
  const [schema, setSchema] = useState<PolicyIntakeSchemaResponse | null>(null);
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [evaluation, setEvaluation] = useState<PolicyEvaluateResponse | null>(null);
  const [loadingSchema, setLoadingSchema] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [error, setError] = useState("");
  const [grievances, setGrievances] = useState<CitizenGrievanceSummary[]>([]);
  const [grievancesLoading, setGrievancesLoading] = useState(false);
  const [grievancesError, setGrievancesError] = useState("");
  const [selectedGrievance, setSelectedGrievance] = useState<CitizenGrievanceDetail | null>(null);
  const [timeline, setTimeline] = useState<CitizenTimelineEvent[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadMyGrievances = async () => {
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
  };

  const openGrievance = async (id: string) => {
    setDetailLoading(true);
    setSelectedGrievance(null);
    setTimeline([]);
    try {
      const [detailResponse, timelineResponse] = await Promise.all([
        citizenApi.getGrievance(id),
        citizenApi.getTimeline(id, { page: 1, page_size: 50 })
      ]);
      setSelectedGrievance(detailResponse.data);
      setTimeline(timelineResponse.data.items);
    } catch {
      setGrievancesError("Unable to load grievance details. Please retry.");
    } finally {
      setDetailLoading(false);
    }
  };

  useEffect(() => {
    void Promise.resolve().then(loadMyGrievances);
  }, []);

  const addAssistantMessage = (text: string) => {
    setMessages(current => [
      ...current,
      { id: Date.now(), sender: "assistant", text }
    ]);
  };

  const convertToWav = async (blob: Blob): Promise<Blob> => {
    const context = new AudioContext();
    try {
      const audioData = await context.decodeAudioData(await blob.arrayBuffer());
      const samples = audioData.getChannelData(0);
      const buffer = new ArrayBuffer(44 + samples.length * 2);
      const view = new DataView(buffer);

      const writeString = (offset: number, value: string) => {
        for (let i = 0; i < value.length; i++) {
          view.setUint8(offset + i, value.charCodeAt(i));
        }
      };

      writeString(0, "RIFF");
      view.setUint32(4, 36 + samples.length * 2, true);
      writeString(8, "WAVE");
      writeString(12, "fmt ");
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true);
      view.setUint16(22, 1, true);
      view.setUint32(24, audioData.sampleRate, true);
      view.setUint32(28, audioData.sampleRate * 2, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeString(36, "data");
      view.setUint32(40, samples.length * 2, true);

      for (let i = 0; i < samples.length; i++) {
        const sample = Math.max(-1, Math.min(1, samples[i]));
        view.setInt16(44 + i * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
      }

      return new Blob([buffer], { type: "audio/wav" });
    } finally {
      await context.close();
    }
  };

  const startVoiceRecording = async () => {
    if (!window.MediaRecorder || !navigator.mediaDevices?.getUserMedia) {
      setError("Voice recording is not supported by this browser.");
      return;
    }

    if (!window.confirm(
      "Do you consent to recording and sending your voice to the transcription service? The transcript will remain editable and will not submit a grievance."
    )) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      const chunks: Blob[] = [];

      recorder.ondataavailable = event => {
        if (event.data.size > 0) chunks.push(event.data);
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach(track => track.stop());
        setIsRecording(false);
        setVoiceBusy(true);
        setError("");

        try {
          const recordedBlob = new Blob(chunks, { type: recorder.mimeType });
          const wavBlob = await convertToWav(recordedBlob);

          if (wavBlob.size > 2 * 1024 * 1024) {
            throw new Error("Recording exceeds the 2 MiB audio limit. Please record a shorter clip.");
          }

          const data = new FormData();
          data.append("file", wavBlob, "saathi-recording.wav");

          const response = await citizenApi.transcribeSpeech(data, language, true);
          const result = response.data as {
            complaint_text: string | null;
            language: string | null;
            needs_review: boolean;
            editable: boolean;
          };

          if (!result.complaint_text?.trim()) {
            throw new Error("No speech could be transcribed. Please try again.");
          }

          setInput(result.complaint_text);
          addAssistantMessage(
            "Voice transcription ready. Please review and edit the text before sending it."
          );
        } catch (error) {
          setError(
            error instanceof Error ? error.message : "Voice transcription failed."
          );
        } finally {
          setVoiceBusy(false);
        }
      };

      recorder.start();
      setMediaRecorder(recorder);
      setIsRecording(true);
    } catch {
      setError("Microphone permission denied or unavailable.");
    }
  };

  const toggleVoiceRecording = () => {
    if (voiceBusy) return;

    if (isRecording && mediaRecorder) {
      mediaRecorder.stop();
      setMediaRecorder(null);
      return;
    }

    void startVoiceRecording();
  };
  const sendMessage = async () => {
    const text = input.trim();
    if (!text) return;

    setMessages(current => [
      ...current,
      { id: Date.now(), sender: "citizen", text }
    ]);
    setInput("");
    setError("");

    // Existing grievance tracking must never enter new-grievance intake.
    const trackingMatch = text.match(
      /\btrack(?:\s+my\s+grievance)?\s*[:#-]?\s*([A-Za-z0-9-]{5,})/i
    );

    if (trackingMatch) {
      const trackingNumber = trackingMatch[1];

      try {
        addAssistantMessage("I am retrieving your grievance status...");

        const detailResponse = await citizenApi.trackGrievance(trackingNumber);
        const grievance = detailResponse.data;

        const timelineResponse = await citizenApi.getTimeline(
          grievance.grievance_id,
          { page: 1, page_size: 50 }
        );

        setSelectedGrievance(grievance);
        setTimeline(timelineResponse.data.items);

        addAssistantMessage(
          `Your grievance ${grievance.tracking_number} is currently ${grievance.status.replaceAll("_", " ")}. Department: ${grievance.department_name}.`
        );
      } catch {
        addAssistantMessage(
          "I could not find that grievance. Please check the tracking number and try again."
        );
      }

      return;
    }

    form.setDescription(text);

    if (text.length < 20) {
      addAssistantMessage(
        "Please explain your problem in a little more detail (at least 20 characters)."
      );
      return;
    }

    try {
      addAssistantMessage("I am analysing your grievance...");
      await form.analyzeWithAi();
    } catch {
      setError("AI analysis failed. Please try again.");
    }
  };

  const loadPolicySchema = async () => {
    if (!categoryId || !talukaName) {
      setError("Please select category and taluka first.");
      return;
    }

    setLoadingSchema(true);
    setError("");
    setSchema(null);
    setAnswers({});
    setEvaluation(null);

    try {
      const response = await citizenApi.getPolicyIntakeSchema(
        categoryId,
        talukaName
      );

      setSchema(response.data);
      addAssistantMessage(
        "Aapki grievance ke liye kuch additional information chahiye. Please neeche diye gaye questions answer karein."
      );
    } catch {
      setError("Policy questions load nahi ho paaye. Please retry karein.");
    } finally {
      setLoadingSchema(false);
    }
  };

  const evaluateAnswers = async () => {
    if (!schema) return;

    setEvaluating(true);
    setError("");

    try {
      const response = await citizenApi.evaluatePolicy({
        category_id: categoryId,
        taluka_name: talukaName,
        answers
      });

      setEvaluation(response.data);

      if (response.data.missing_fields.length > 0 ||
          response.data.invalid_fields.length > 0) {
        addAssistantMessage(
          "Kuch answers incomplete ya invalid hain. Please highlighted questions check karein."
        );
      } else {
        addAssistantMessage(
          "Policy questions complete hain. Ab aap apni grievance review kar sakte hain."
        );
      }
    } catch {
      setError("Policy evaluation failed. Please try again.");
    } finally {
      setEvaluating(false);
    }
  };

  const canContinue =
    Boolean(evaluation) &&
    evaluation!.missing_fields.length === 0 &&
    evaluation!.invalid_fields.length === 0;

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
          className="saathi-new-chat"
          onClick={() => window.location.reload()}
        >
          <Plus size={18} /> New Conversation
        </button>

        <div className="saathi-sidebar-section">
          <span className="saathi-section-label">{copy.space}</span>
          <div className="saathi-sidebar-item active">
            <MessageCircle size={17} /> Current conversation
          </div>
          <button
            type="button"
            className="saathi-sidebar-item"
            onClick={() => {
              setSelectedGrievance(null);
              void loadMyGrievances();
            }}
          >
            <FileText size={17} /> My complaints ({grievances.length})
          </button>

          <div className="saathi-grievance-list">
            {grievancesLoading && <p className="saathi-muted">Loading complaints...</p>}
            {grievancesError && <p className="saathi-error">{grievancesError}</p>}
            {!grievancesLoading && grievances.length === 0 && (
              <p className="saathi-muted">No submitted grievances yet.</p>
            )}
            {grievances.map(item => (
              <button
                type="button"
                key={item.grievance_id}
                className={`saathi-grievance-item ${
                  selectedGrievance?.grievance_id === item.grievance_id ? "selected" : ""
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
            <Clock3 size={17} /> Saved drafts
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
                    <select
            className="saathi-language"
            aria-label="Select language"
            value={language}
            onChange={(event) =>
              setLanguage(event.target.value as "en" | "hi" | "mr")
            }
          >
            <option value="en">English</option>
            <option value="hi">हिन्दी</option>
            <option value="mr">मराठी</option>
          </select>
        </header>

        <div className="saathi-conversation">
          <div className="saathi-messages">
            {messages.map(message => (
              <div
                key={message.id}
                className={`saathi-message ${message.sender}`}
              >
                {message.sender === "assistant" && (
                  <span className="saathi-avatar">S</span>
                )}
                <div className="saathi-bubble">{message.text}</div>
              </div>
            ))}
          </div>

          {(detailLoading || selectedGrievance) && (
            <section className="saathi-workflow-card saathi-grievance-detail">
              {detailLoading && <p>Loading grievance details...</p>}

              {selectedGrievance && (
                <>
                  <h3>{selectedGrievance.title}</h3>
                  <p><strong>Tracking number:</strong> {selectedGrievance.tracking_number}</p>
                  <p><strong>Status:</strong> {selectedGrievance.status.replaceAll("_", " ")}</p>
                  <p><strong>Department:</strong> {selectedGrievance.department_name}</p>
                  <p><strong>Taluka:</strong> {selectedGrievance.taluka_name}</p>
                  <p><strong>Priority:</strong> {selectedGrievance.priority}</p>
                  <p><strong>Submitted:</strong> {new Date(selectedGrievance.submitted_at).toLocaleString()}</p>
                  <p>{selectedGrievance.description}</p>

                  <h4>Grievance timeline</h4>
                  {timeline.length === 0 && <p>No timeline events available.</p>}
                  {timeline.map(event => (
                    <div className="saathi-timeline-event" key={event.event_id}>
                      <strong>{event.event_type.replaceAll("_", " ")}</strong>
                      <span>{event.new_status.replaceAll("_", " ")}</span>
                      <small>{new Date(event.occurred_at).toLocaleString()}</small>
                    </div>
                  ))}
                </>
              )}
            </section>
          )}

          {form.step === "review" && (
            <ReviewConfirmScreen
              state={form.state}
              errors={form.errors}
              submitting={form.submitting}
              onConfirmChange={form.setFinalConfirmed}
              onEditBack={() => form.setStep("form")}
              onSubmit={() => void form.submitGrievance()}
            />
          )}
          {form.step === "receipt" && form.state.receipt && (
            <SubmissionReceiptScreen state={form.state} onReset={form.resetAll} />
          )}
          {form.step === "form" && form.state.description && (
            <section className="saathi-workflow-card">
              <h3>Your grievance details</h3>

              <label htmlFor="saathi-title">Grievance title</label>
              <input
                id="saathi-title"
                value={form.state.title}
                onChange={event => form.setTitle(event.target.value)}
              />

              <label htmlFor="saathi-category">Category</label>
              <select
                id="saathi-category"
                value={categoryId}
                onChange={event => {
                  setCategoryId(event.target.value);
                  setSchema(null);
                  setEvaluation(null);
                }}
              >
                <option value="">Select category</option>
                {form.categories.map(category => (
                  <option
                    key={category.category_id}
                    value={category.category_id}
                  >
                    {category.category} — {category.subcategory}
                  </option>
                ))}
              </select>

              <label htmlFor="saathi-taluka">Taluka</label>
              <select
                id="saathi-taluka"
                value={talukaName}
                onChange={event => {
                  setTalukaName(event.target.value);
                  setSchema(null);
                  setEvaluation(null);
                }}
              >
                <option value="">{copy.selectTaluka}</option>
                {form.talukaOptions.map(taluka => (
                  <option key={taluka} value={taluka}>
                    {taluka}
                  </option>
                ))}
              </select>

              <button
                type="button"
                className="saathi-primary-action"
                onClick={() => void loadPolicySchema()}
                disabled={loadingSchema || !categoryId || !talukaName}
              >
                {loadingSchema
                  ? <LoaderCircle size={17} />
                  : <ShieldCheck size={17} />}
                Load policy questions
              </button>
            </section>
          )}

          {form.step === "review" && (
            <ReviewConfirmScreen
              state={form.state}
              errors={form.errors}
              submitting={form.submitting}
              onConfirmChange={form.setFinalConfirmed}
              onEditBack={() => form.setStep("form")}
              onSubmit={() => void form.submitGrievance()}
            />
          )}
          {form.step === "receipt" && form.state.receipt && (
            <SubmissionReceiptScreen state={form.state} onReset={form.resetAll} />
          )}
          {form.step === "form" && form.state.description && (
            <section className="saathi-workflow-card">
              <h3>{copy.location}</h3>

              <button
                type="button"
                className="saathi-primary-action"
                onClick={form.detectGpsLocation}
              >
                Detect my location
              </button>

              <label htmlFor="saathi-location">Select your taluka</label>
              <select
                id="saathi-location"
                value={form.state.location.talukaName}
                onChange={(event) => form.setTalukaName(event.target.value)}
              >
                <option value="">{copy.selectTaluka}</option>
                {form.talukaOptions.map((taluka) => (
                  <option key={taluka} value={taluka}>{taluka}</option>
                ))}
              </select>

              <label htmlFor="saathi-location-description">{copy.address}</label>
              <input
                id="saathi-location-description"
                value={form.state.location.locationDescription}
                onChange={(event) => form.setLocationDescription(event.target.value)}
                placeholder="Enter locality or landmark"
              />

              <label>
                <input
                  type="checkbox"
                  checked={form.state.location.confirmed}
                  onChange={(event) => form.setLocationConfirmed(event.target.checked)}
                />
                I confirm this grievance location.
              </label>

              <h3>{copy.evidence}</h3>
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp"
                multiple
                onChange={(event) => {
                  const files = Array.from(event.target.files ?? []);
                  form.addEvidenceFiles(files);
                  event.target.value = "";
                }}
              />

              {form.state.evidence.map((item) => (
                <div key={item.id} className="saathi-evidence-item">
                  <span>{item.name}</span>
                  <button
                    type="button"
                    onClick={() => form.removeEvidenceFile(item.id)}
                  >
                    Remove
                  </button>
                </div>
              ))}
            </section>
          )}
          {schema && (
            <section className="saathi-workflow-card">
              <DynamicPolicyQuestions
                fields={schema.fields}
                answers={answers}
                missingFields={evaluation?.missing_fields}
                onChange={(fieldId, value) => {
                  setAnswers(current => ({
                    ...current,
                    [fieldId]: value
                  }));
                  setEvaluation(null);
                }}
              />

              <button
                type="button"
                className="saathi-primary-action"
                onClick={() => void evaluateAnswers()}
                disabled={evaluating}
              >
                {evaluating
                  ? <LoaderCircle size={17} />
                  : <ShieldCheck size={17} />}
                Evaluate answers
              </button>

              {evaluation && (
                <p role="status">
                  {canContinue
                    ? "All policy questions passed validation."
                    : "Please complete the missing or invalid answers."}
                </p>
              )}

              {canContinue && (
                <button
                  type="button"
                  className="saathi-primary-action"
                  onClick={() => {
                    form.setPolicyContext(schema.policy_revision, answers);
                    form.continueToReview();
                  }}
                >
                  Continue to review
                </button>
              )}
            </section>
          )}

          {error && <p className="saathi-error" role="alert">{error}</p>}
        </div>

        <div className="saathi-composer-area">
          <div className="saathi-composer">
            <button className="saathi-icon-button" aria-label="Attachments" disabled>
              <Paperclip size={20} />
            </button>

            <input
              value={input}
              onChange={event => setInput(event.target.value)}
              onKeyDown={event => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void sendMessage();
                }
              }}
              placeholder={copy.placeholder}
            />

            <button
              type="button"
              className="saathi-icon-button"
              aria-label={isRecording ? "Stop recording" : "Start voice recording"}
              onClick={toggleVoiceRecording}
              disabled={voiceBusy}
              title={isRecording ? "Stop recording" : "Record voice"}
            >
              {voiceBusy ? (
                <LoaderCircle size={20} />
              ) : (
                <Mic size={20} color={isRecording ? "#dc2626" : undefined} />
              )}
            </button>

            <button
              className="saathi-send-button"
              onClick={() => void sendMessage()}
              aria-label="Send message"
            >
              <Send size={19} />
            </button>
          </div>

          <p className="saathi-disclaimer">
            {copy.disclaimer}
          </p>
        </div>
      </section>
    </main>
  );
}

