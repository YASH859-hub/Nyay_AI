import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2, Image as ImageIcon } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import AIResolutionGuidanceCard from "../../components/citizen/AIResolutionGuidanceCard";
import EvidenceGallery from "../../components/citizen/EvidenceGallery";
import PriorityBadge from "../../components/citizen/PriorityBadge";
import StateNotice from "../../components/citizen/StateNotice";
import StatusBadge from "../../components/citizen/StatusBadge";
import {
  citizenApi,
  type CitizenAIResolutionGuidance,
  type CitizenGrievanceDetail,
  type CitizenTimelineEvent,
  type GrievanceStatus,
} from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";

type ActionMode =
  | "CONFIRM_RESOLUTION"
  | "DISPUTE_RESOLUTION"
  | "REOPEN_CLOSED_GRIEVANCE";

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
  const notFoundText = t("grievanceNotFound");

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
              <h2 className="citizen-section-title">{t("resolution")}</h2>
              <p style={{ margin: 0, lineHeight: 1.65 }}>
                {detail.resolution.public_resolution_summary}
              </p>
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
            onRefresh={() => setAiNonce((n) => n + 1)}
          />

          {detail.available_actions.length > 0 && detail.resolution && (
            <section className="citizen-page__card citizen-section-gap">
              <h2 className="citizen-section-title">{t("availableActions")}</h2>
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
                    <label>
                      {t("actionReason")}
                      <textarea
                        className="citizen-page__textarea"
                        value={reason}
                        onChange={(event) => setReason(event.target.value)}
                        minLength={10}
                        maxLength={2000}
                      />
                    </label>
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
