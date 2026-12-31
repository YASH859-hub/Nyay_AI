import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2, Image as ImageIcon } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import AIResolutionGuidanceCard from "../../components/citizen/AIResolutionGuidanceCard";
import EvidenceGallery from "../../components/citizen/EvidenceGallery";
import PriorityBadge from "../../components/citizen/PriorityBadge";
import SpeakButton from "../../components/citizen/SpeakButton";
import StateNotice from "../../components/citizen/StateNotice";
import StatusBadge from "../../components/citizen/StatusBadge";
import {
  citizenApi,
  type CitizenAIResolutionGuidance,
  type CitizenGrievanceDetail,
  type CitizenResolutionSpeechText,
  type CitizenTimelineEvent,
  type GrievanceStatus,
} from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import {
  appendSpokenReason,
  isReasonLongEnough,
  MAX_DISPUTE_REASON_LENGTH,
  MIN_DISPUTE_REASON_LENGTH,
  parseVoiceResolutionDecision,
  type ResolutionActionMode,
} from "../../utils/voiceDecision";
import { VoiceRecorder } from "../../utils/voiceRecorder";
import { Mic, Square } from "lucide-react";
import { useRef } from "react";

type ActionMode = ResolutionActionMode;

export default function GrievanceDetails() {
  const { id = "" } = useParams();
  const { language, t } = useLanguage();
  const [detail, setDetail] = useState<CitizenGrievanceDetail | null>(null);
  const [timeline, setTimeline] = useState<CitizenTimelineEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionMode, setActionMode] = useState<ActionMode | null>(null);
  const [reason, setReason] = useState("");
  const [comment, setComment] = useState("");
  const [rating, setRating] = useState("");
  const [actionLoading, setActionLoading] = useState(false);
  const [actionMessage, setActionMessage] = useState("");
  const [actionIsError, setActionIsError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [aiGuidance, setAiGuidance] = useState<CitizenAIResolutionGuidance | null>(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiError, setAiError] = useState("");
  const [aiNonce, setAiNonce] = useState(0);
  const voiceRecorderRef = useRef<VoiceRecorder | null>(null);
  const [voiceConsent, setVoiceConsent] = useState(false);
  const [voiceRecording, setVoiceRecording] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [voiceTranscript, setVoiceTranscript] = useState("");
  const [voiceFeedback, setVoiceFeedback] = useState("");
  const [voiceIsError, setVoiceIsError] = useState(false);
  const [voiceTargetMode, setVoiceTargetMode] = useState<"decision" | "reason">("decision");
  const [voiceDetectedLanguage, setVoiceDetectedLanguage] = useState<Language | null>(null);
  const [resolutionSpeechText, setResolutionSpeechText] = useState<CitizenResolutionSpeechText | null>(null);
  const [resolutionSpeechLoading, setResolutionSpeechLoading] = useState(false);
  const notFoundText = t("grievanceNotFound");

  useEffect(() => {
    let active = true;
    const loadSpeechText = async () => {
      const resolutionId = detail?.resolution?.resolution_id;
      if (!detail?.grievance_id || !resolutionId) {
        setResolutionSpeechText(null);
        setResolutionSpeechLoading(false);
        return;
      }
      setResolutionSpeechLoading(true);
      try {
        const res = await citizenApi.getResolutionSpeechText(detail.grievance_id);
        if (active && res.data.resolution_id === resolutionId) {
          setResolutionSpeechText(res.data);
        }
      } catch {
        if (active) setResolutionSpeechText(null);
      } finally {
        if (active) setResolutionSpeechLoading(false);
      }
    };
    void Promise.resolve().then(loadSpeechText);
    return () => {
      active = false;
    };
  }, [detail?.grievance_id, detail?.resolution?.resolution_id]);

  useEffect(() => {
    return () => {
      voiceRecorderRef.current?.cancel();
    };
  }, []);

  useEffect(() => {
    let active = true;
    const loadGuidance = async () => {
      if (!detail?.grievance_id) {
        setAiGuidance(null);
        setAiLoading(false);
        setAiError("");
        return;
      }

      setAiLoading(true);
      setAiError("");
      try {
        const response = await citizenApi.getResolutionGuidance(
          detail.grievance_id,
        );
        if (active) setAiGuidance(response.data);
      } catch {
        if (active) {
          setAiGuidance(null);
          setAiError("Unable to load AI resolution analysis right now.");
        }
      } finally {
        if (active) setAiLoading(false);
      }
    };
    void Promise.resolve().then(loadGuidance);
    return () => {
      active = false;
    };
  }, [detail?.grievance_id, aiNonce]);

  const loadDetail = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [detailResponse, timelineResponse] = await Promise.all([
        citizenApi.getGrievance(id),
        citizenApi.getTimeline(id, { page: 1, page_size: 100 }),
      ]);
      setDetail(detailResponse.data);
      setTimeline(
        [...timelineResponse.data.items].sort(
          (a, b) => a.event_sequence - b.event_sequence,
        ),
      );
    } catch {
      setError(notFoundText);
    } finally {
      setLoading(false);
    }
  }, [id, notFoundText]);

  useEffect(() => {
    let active = true;
    Promise.all([
      citizenApi.getGrievance(id),
      citizenApi.getTimeline(id, { page: 1, page_size: 100 }),
    ])
      .then(([detailResponse, timelineResponse]) => {
        if (!active) return;
        setDetail(detailResponse.data);
        setTimeline(
          [...timelineResponse.data.items].sort(
            (a, b) => a.event_sequence - b.event_sequence,
          ),
        );
      })
      .catch(() => {
        if (active) setError(notFoundText);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [id, attempt, notFoundText]);

  const formatDate = (value: string) =>
    new Intl.DateTimeFormat(
      language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN",
      { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" },
    ).format(new Date(value));

  const statusText = (status: GrievanceStatus) => {
    const labels: Record<GrievanceStatus, string> = {
      SUBMITTED: t("statusSubmitted"),
      ASSIGNED: t("statusAssigned"),
      IN_PROGRESS: t("statusInProgress"),
      REOPENED: t("statusReopened"),
      RESOLVED: t("statusResolved"),
      CLOSED: t("statusClosed"),
    };
    return labels[status];
  };

  const actorText = (actor: CitizenTimelineEvent["actor_type"]) => {
    const labels: Record<CitizenTimelineEvent["actor_type"], string> = {
      CITIZEN: t("actorCitizen"),
      STAFF: t("actorStaff"),
      ADMIN: t("actorAdmin"),
      SYSTEM: t("actorSystem"),
    };
    return labels[actor];
  };

  async function handleVoiceDecisionStop() {
    const recorder = voiceRecorderRef.current;
    if (!recorder || !detail) return;
    setVoiceRecording(false);
    setVoiceBusy(true);
    setVoiceFeedback("");
    setVoiceIsError(false);
    try {
      const wavBlob = await recorder.stopAndConvert();
      const formData = new FormData();
      formData.append("file", wavBlob, "decision.wav");
      const resp = await citizenApi.transcribeSpeech(formData, "auto", voiceConsent);
      const data = resp.data as {
        complaint_text?: string | null;
        language?: string | null;
        fallback?: string | null;
        uncertainty?: string | null;
      };
      if (data.language) {
        const lowerLang = data.language.toLowerCase();
        if (lowerLang.startsWith("mr")) setVoiceDetectedLanguage("mr");
        else if (lowerLang.startsWith("hi")) setVoiceDetectedLanguage("hi");
        else if (lowerLang.startsWith("en")) setVoiceDetectedLanguage("en");
      }
      const spoken = data.complaint_text?.trim() || "";
      if (!spoken) {
        setVoiceIsError(true);
        setVoiceFeedback(
          data.fallback === "text_or_retry" || data.uncertainty === "unavailable"
            ? "Speech service is unavailable right now. Please retry or select an action button below."
            : "No speech detected. Please try again or select an action button below.",
        );
        return;
      }
      setVoiceTranscript(spoken);
      if (voiceTargetMode === "reason") {
        const nextReason = appendSpokenReason(reason, spoken, MAX_DISPUTE_REASON_LENGTH);
        setReason(nextReason);
        setActionMessage("");
        if (!isReasonLongEnough(nextReason)) {
          setVoiceIsError(true);
          setVoiceFeedback(
            `Reason is ${nextReason.trim().length} characters (minimum ${MIN_DISPUTE_REASON_LENGTH}). Tap "Add details by voice" to say more, or edit the text below. Nothing was submitted.`,
          );
        } else {
          setVoiceIsError(false);
          setVoiceFeedback(
            "Reason updated from your voice (NOT submitted yet). Review or edit if needed, then click Submit to confirm.",
          );
        }
        return;
      }
      const availableModes = detail.available_actions.filter(
        (a): a is ActionMode =>
          a === "CONFIRM_RESOLUTION" ||
          a === "DISPUTE_RESOLUTION" ||
          a === "REOPEN_CLOSED_GRIEVANCE",
      );
      const parsed = parseVoiceResolutionDecision(spoken, availableModes);
      if (parsed.decision === "UNCLEAR") {
        setVoiceIsError(true);
        setVoiceFeedback(
          "Could not determine whether you want to accept, dispute, or reopen. Please speak clearly again or choose a button below. Nothing was submitted.",
        );
        return;
      }
      setActionMode(parsed.decision);
      setActionMessage("");
      if (parsed.decision === "CONFIRM_RESOLUTION") {
        setComment(spoken.slice(0, 1000));
        setVoiceFeedback(
          "Prepared: Confirm Resolution (NOT submitted yet). Please review and click Submit to confirm.",
        );
      } else {
        const nextReason = appendSpokenReason(reason, spoken, MAX_DISPUTE_REASON_LENGTH);
        setReason(nextReason);
        const label =
          parsed.decision === "DISPUTE_RESOLUTION"
            ? "Dispute Resolution"
            : "Reopen Grievance";
        if (!isReasonLongEnough(nextReason)) {
          setVoiceIsError(true);
          setVoiceFeedback(
            `Prepared: ${label} (NOT submitted yet). Your spoken reason is only ${nextReason.trim().length} characters (minimum ${MIN_DISPUTE_REASON_LENGTH}). Tap "Add details by voice" to explain more without typing.`,
          );
        } else {
          setVoiceIsError(false);
          setVoiceFeedback(
            `Prepared: ${label} (NOT submitted yet). Edit your reason if needed or add more by voice, then click Submit to confirm.`,
          );
        }
      }
    } catch {
      setVoiceIsError(true);
      setVoiceFeedback("Voice transcription failed. Please retry or choose an action button below.");
    } finally {
      voiceRecorderRef.current = null;
      setVoiceBusy(false);
    }
  }

  async function handleVoiceDecisionStart(target: "decision" | "reason" = "decision") {
    if (!voiceConsent || voiceRecording || voiceBusy) return;
    setVoiceTargetMode(target);
    setVoiceFeedback("");
    setVoiceTranscript("");
    setVoiceIsError(false);
    const recorder = new VoiceRecorder();
    voiceRecorderRef.current = recorder;
    try {
      await recorder.start(() => {
        void handleVoiceDecisionStop();
      });
      setVoiceRecording(true);
    } catch (err) {
      const code = err instanceof Error ? err.message : "";
      setVoiceIsError(true);
      if (code === "MICROPHONE_PERMISSION_DENIED") {
        setVoiceFeedback("Microphone permission denied. Allow microphone access or choose a button below.");
      } else if (code === "MICROPHONE_NOT_FOUND") {
        setVoiceFeedback("No microphone detected. Please choose an action button below.");
      } else {
        setVoiceFeedback("Voice recording is unavailable in this browser. Please choose an action button below.");
      }
    }
  }

  async function submitAction() {
    if (!detail?.resolution || !actionMode) return;
    if (
      actionMode !== "CONFIRM_RESOLUTION" &&
      reason.trim().length < 10
    ) {
      setActionIsError(true);
      setActionMessage(t("actionReasonMinError"));
      return;
    }

    setActionLoading(true);
    setActionMessage("");
    setActionIsError(false);
    try {
      const idempotencyKey = crypto.randomUUID();
      const payload = {
        resolution_id: detail.resolution.resolution_id,
        expected_version: detail.version,
      };
      if (actionMode === "CONFIRM_RESOLUTION") {
        await citizenApi.confirmResolution(
          id,
          {
            ...payload,
            rating: rating ? Number(rating) : undefined,
            comment: comment.trim() || undefined,
          },
          idempotencyKey,
        );
      } else if (actionMode === "DISPUTE_RESOLUTION") {
        await citizenApi.dispute(
          id,
          { ...payload, reason: reason.trim() },
          idempotencyKey,
        );
      } else {
        await citizenApi.reopen(
          id,
          { ...payload, reason: reason.trim() },
          idempotencyKey,
        );
      }
      setActionIsError(false);
      setActionMessage(t("actionSuccess"));
      setActionMode(null);
      setReason("");
      setComment("");
      setRating("");
      await loadDetail();
    } catch {
      setActionIsError(true);
      setActionMessage(t("actionError"));
    } finally {
      setActionLoading(false);
    }
  }

  return (
    <CitizenPageShell active="grievances">
      <Link to="/citizen/grievances" className="citizen-page__back">
        <ArrowLeft size={16} aria-hidden="true" />{t("backToGrievances")}
      </Link>

      <section className="citizen-page__heading">
        <h1>{t("detailsTitle")}</h1>
        <p>{t("detailsSubtitle")}</p>
      </section>

      {loading ? (
        <StateNotice variant="loading" message={t("loadingGrievances")} />
      ) : error || !detail ? (
        <StateNotice
          variant="error"
          message={error || t("grievanceNotFound")}
          actionLabel={t("retry")}
          onAction={() => {
            setLoading(true);
            setError("");
            setAttempt((value) => value + 1);
          }}
        />
      ) : (
        <>
          <section className="citizen-page__card">
            <div className="citizen-page__detail-grid">
              <div>
                <small>{t("reference")}</small>
                <strong className="citizen-mono">{detail.tracking_number}</strong>
              </div>
              <div>
                <small>{t("currentStatus")}</small>
                <StatusBadge status={detail.status} overdue={detail.is_overdue} />
              </div>
              <div className="full">
                <small>{t("grievance")}</small>
                <strong>{detail.title}</strong>
              </div>
              <div>
                <small>{t("priority")}</small>
                <PriorityBadge priority={detail.priority} />
              </div>
              <div><small>{t("submittedAt")}</small><strong>{formatDate(detail.submitted_at)}</strong></div>
              <div><small>{t("department")}</small><strong>{detail.department_name}</strong></div>
              <div><small>{t("location")}</small><strong>{detail.location_description || detail.taluka_name}</strong></div>
              <div><small>{t("category")}</small><strong>{detail.category}</strong></div>
              <div><small>{t("subcategory")}</small><strong>{detail.subcategory}</strong></div>
              <div><small>{t("sla")}</small><strong>{detail.sla_days} {t("daysUnit")}</strong></div>
              <div><small>{t("slaDueAt")}</small><strong>{formatDate(detail.sla_due_at)}</strong></div>
              <div><small>{t("lastUpdated")}</small><strong>{formatDate(detail.updated_at)}</strong></div>
              {detail.reopening_count > 0 && (
                <div><small>{t("reopeningCount")}</small><strong>{detail.reopening_count}</strong></div>
              )}
              <div className="full">
                <small>{t("description")}</small>
                <p>{detail.description}</p>
              </div>
            </div>
          </section>

          <section className="citizen-page__card citizen-section-gap">
            <h2 className="citizen-section-title">
              <ImageIcon
                size={18}
                aria-hidden="true"
                style={{ verticalAlign: "text-bottom", marginRight: 8 }}
              />
              {t("evidenceSectionTitle")}
            </h2>
            <EvidenceGallery grievanceId={detail.grievance_id} />
          </section>

          {detail.resolution && (
            <section className="citizen-page__card citizen-section-gap">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
                <h2 className="citizen-section-title" style={{ margin: 0 }}>{t("resolution")}</h2>
                <SpeakButton
                  showVoiceSelector
                  language={resolutionSpeechText?.playback_language}
                  preferredLanguage={detail.original_language}
                  speechSource={
                    !detail.is_sensitive && !detail.identity_hiding
                      ? {
                          kind: "resolution_summary",
                          grievanceId: detail.grievance_id,
                          language: detail.original_language,
                        }
                      : undefined
                  }
                  text={
                    resolutionSpeechText?.playback_text ??
                    detail.resolution.public_resolution_summary
                  }
                />
              </div>
              <p style={{ margin: 0, lineHeight: 1.65 }}>
                {detail.resolution.public_resolution_summary}
              </p>
              {resolutionSpeechLoading && (
                <small style={{ display: "block", marginTop: 6, color: "#475569", fontSize: "0.75rem" }}>
                  Preparing voice playback in the complaint language...
                </small>
              )}
              {resolutionSpeechText?.translated && (
                <small role="status" style={{ display: "block", marginTop: 6, color: "#1e40af", fontSize: "0.75rem" }}>
                  Voice playback translated to {resolutionSpeechText.playback_language} via local model ({resolutionSpeechText.translation_provider}). Official officer text above is preserved unchanged.
                </small>
              )}
              {resolutionSpeechText &&
                !resolutionSpeechText.translated &&
                resolutionSpeechText.fallback_reason && (
                  <small role="status" style={{ display: "block", marginTop: 6, color: "#92400e", fontSize: "0.75rem" }}>
                    No approved {resolutionSpeechText.original_language} translation is available right now ({resolutionSpeechText.fallback_reason}). Original officer resolution is preserved above.
                  </small>
                )}
              <div className="citizen-resolution-meta">
                <span>{formatDate(detail.resolution.resolved_at)}</span>
                <span>
                  {t("resolvedWithinSla")}:{" "}
                  <strong>{detail.resolution.resolved_within_sla ? t("yesLabel") : t("noLabel")}</strong>
                </span>
              </div>
            </section>
          )}

          <AIResolutionGuidanceCard
            guidance={aiGuidance}
            loading={aiLoading}
            error={aiError}
            grievanceLanguage={detail.original_language}
            onRefresh={() => setAiNonce((n) => n + 1)}
          />

          {detail.available_actions.length > 0 && detail.resolution && (
            <section className="citizen-page__card citizen-section-gap">
              <h2 className="citizen-section-title">{t("availableActions")}</h2>
              <div
                style={{
                  padding: "12px",
                  borderRadius: 10,
                  background: "#f8fafc",
                  border: "1px solid #cbd5e1",
                  marginBottom: 14,
                  display: "grid",
                  gap: 8,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                  <strong style={{ fontSize: "0.9rem", color: "#0f2547" }}>
                    Respond by voice (accept, dispute, or reopen)
                  </strong>
                  <SpeakButton
                    compact
                    preferredLanguage={voiceDetectedLanguage ?? detail.original_language}
                    speechSource={{
                      kind: "ui_message",
                      messageKey: "resolution_decision_prompt",
                      language: voiceDetectedLanguage ?? detail.original_language,
                    }}
                    text="Say whether you accept the resolution, want to dispute it, or want to reopen the grievance. Nothing is submitted until you confirm."
                  />
                </div>
                <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "0.85rem" }}>
                  <input
                    type="checkbox"
                    checked={voiceConsent}
                    onChange={(event) => setVoiceConsent(event.target.checked)}
                  />
                  <span>I consent to transcribing my voice response (audio is not stored).</span>
                </label>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {!voiceRecording ? (
                    <button
                      type="button"
                      className="citizen-page__button secondary"
                      disabled={!voiceConsent || voiceBusy}
                      onClick={() => void handleVoiceDecisionStart()}
                    >
                      <Mic size={15} aria-hidden="true" />
                      {voiceBusy ? t("pleaseWait") : "Speak choice"}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="citizen-page__button"
                      onClick={() => void handleVoiceDecisionStop()}
                    >
                      <Square size={14} aria-hidden="true" />
                      Stop &amp; review
                    </button>
                  )}
                </div>
                {voiceTranscript && (
                  <small style={{ color: "#334155" }}>
                    Heard: <em>&ldquo;{voiceTranscript}&rdquo;</em>
                  </small>
                )}
                {voiceFeedback && (
                  <StateNotice
                    variant={voiceIsError ? "error" : "info"}
                    message={voiceFeedback}
                  />
                )}
              </div>
              <div className="citizen-page__actions" style={{ justifyContent: "flex-start" }}>
                {detail.available_actions.includes("CONFIRM_RESOLUTION") && (
                  <button
                    type="button"
                    className="citizen-page__button"
                    onClick={() => {
                      setActionMode("CONFIRM_RESOLUTION");
                      setActionMessage("");
                    }}
                  >
                    <CheckCircle2 size={17} aria-hidden="true" />{t("confirmResolution")}
                  </button>
                )}
                {detail.available_actions.includes("DISPUTE_RESOLUTION") && (
                  <button
                    type="button"
                    className="citizen-page__button secondary"
                    onClick={() => {
                      setActionMode("DISPUTE_RESOLUTION");
                      setActionMessage("");
                    }}
                  >
                    {t("disputeResolution")}
                  </button>
                )}
                {detail.available_actions.includes("REOPEN_CLOSED_GRIEVANCE") && (
                  <button
                    type="button"
                    className="citizen-page__button secondary"
                    onClick={() => {
                      setActionMode("REOPEN_CLOSED_GRIEVANCE");
                      setActionMessage("");
                    }}
                  >
                    {t("reopenGrievance")}
                  </button>
                )}
              </div>

              {actionMode && (
                <div className="citizen-page__action-form">
                  {actionMode === "CONFIRM_RESOLUTION" && (
                    <>
                      <label>
                        {t("rating")}
                        <select
                          className="citizen-page__select"
                          value={rating}
                          onChange={(event) => setRating(event.target.value)}
                        >
                          <option value="">—</option>
                          {[1, 2, 3, 4, 5].map((value) => (
                            <option key={value} value={value}>{value}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        {t("actionComment")}
                        <textarea
                          className="citizen-page__textarea"
                          value={comment}
                          onChange={(event) => setComment(event.target.value)}
                          maxLength={1000}
                        />
                      </label>
                    </>
                  )}
                  {actionMode !== "CONFIRM_RESOLUTION" && (
                    <div style={{ display: "grid", gap: 8 }}>
                      <label>
                        {t("actionReason")}
                        <textarea
                          className="citizen-page__textarea"
                          value={reason}
                          onChange={(event) => setReason(event.target.value)}
                          minLength={MIN_DISPUTE_REASON_LENGTH}
                          maxLength={MAX_DISPUTE_REASON_LENGTH}
                        />
                      </label>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                        <small style={{ color: isReasonLongEnough(reason) ? "#065f46" : "#92400e", fontSize: "0.78rem" }}>
                          {reason.trim().length} / {MAX_DISPUTE_REASON_LENGTH} chars
                          {isReasonLongEnough(reason) ? " (ready to review & submit)" : ` (minimum ${MIN_DISPUTE_REASON_LENGTH} required)`}
                        </small>
                        {!voiceRecording ? (
                          <button
                            type="button"
                            className="citizen-page__button secondary"
                            style={{ minHeight: 34, padding: "4px 12px", fontSize: 12 }}
                            disabled={!voiceConsent || voiceBusy}
                            onClick={() => void handleVoiceDecisionStart("reason")}
                          >
                            <Mic size={14} aria-hidden="true" />
                            {voiceBusy ? t("pleaseWait") : reason.trim() ? "Add details by voice" : "Record reason by voice"}
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="citizen-page__button"
                            style={{ minHeight: 34, padding: "4px 12px", fontSize: 12 }}
                            onClick={() => void handleVoiceDecisionStop()}
                          >
                            <Square size={13} aria-hidden="true" />
                            Stop &amp; append
                          </button>
                        )}
                      </div>
                      {!voiceConsent && (
                        <small style={{ color: "#475569", fontSize: "0.76rem" }}>
                          Check the voice consent box above to record or append your reason by voice.
                        </small>
                      )}
                    </div>
                  )}
                  <div className="citizen-page__actions">
                    <button
                      type="button"
                      className="citizen-page__button secondary"
                      onClick={() => {
                        setActionMode(null);
                        setActionMessage("");
                      }}
                    >
                      {t("actionCancel")}
                    </button>
                    <button
                      type="button"
                      className="citizen-page__button"
                      disabled={actionLoading}
                      onClick={() => void submitAction()}
                    >
                      {actionLoading ? t("actionLoading") : t("submitAction")}
                    </button>
                  </div>
                </div>
              )}
              {actionMessage && (
                <div style={{ marginTop: 12 }}>
                  <StateNotice
                    variant={actionIsError ? "error" : "info"}
                    message={actionMessage}
                  />
                </div>
              )}
            </section>
          )}

          <section className="citizen-page__card citizen-section-gap">
            <h2 className="citizen-section-title">{t("timelineTitle")}</h2>
            {timeline.length === 0 ? (
              <StateNotice variant="empty" message={t("noTimeline")} />
            ) : (
              <ol className="citizen-page__timeline">
                {timeline.map((event) => (
                  <li key={event.event_id}>
                    <span className="citizen-page__timeline-dot" aria-hidden="true">
                      <CheckCircle2 size={15} />
                    </span>
                    <div>
                      <strong>{statusText(event.new_status)}</strong>
                      <small>{formatDate(event.occurred_at)} · {actorText(event.actor_type)}</small>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </section>
        </>
      )}
    </CitizenPageShell>
  );
}
