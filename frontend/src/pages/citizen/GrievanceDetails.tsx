import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2 } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import {
  citizenApi,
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
  const notFoundText = t("grievanceNotFound");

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
      setError(t("grievanceNotFound"));
    } finally {
      setLoading(false);
    }
  }, [id, t]);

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
  }, [id, notFoundText]);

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

  async function submitAction() {
    if (!detail?.resolution || !actionMode) return;
    if (
      actionMode !== "CONFIRM_RESOLUTION" &&
      reason.trim().length < 10
    ) {
      setActionMessage(t("actionError"));
      return;
    }

    setActionLoading(true);
    setActionMessage("");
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
      setActionMessage(t("actionSuccess"));
      setActionMode(null);
      setReason("");
      setComment("");
      setRating("");
      await loadDetail();
    } catch {
      setActionMessage(t("actionError"));
    } finally {
      setActionLoading(false);
    }
  }

  return (
    <CitizenPageShell active="grievances">
      <Link to="/citizen/grievances" className="citizen-page__back">
        <ArrowLeft size={16} />{t("backToGrievances")}
      </Link>

      <section className="citizen-page__heading">
        <h1>{t("detailsTitle")}</h1>
        <p>{t("detailsSubtitle")}</p>
      </section>

      {loading ? (
        <div className="citizen-page__card" aria-live="polite">{t("loadingGrievances")}</div>
      ) : error || !detail ? (
        <div className="citizen-page__alert" role="alert">{error || t("grievanceNotFound")}</div>
      ) : (
        <>
          <section className="citizen-page__card">
            <div className="citizen-page__detail-grid">
              <div>
                <small>{t("reference")}</small>
                <strong>{detail.tracking_number}</strong>
              </div>
              <div>
                <small>{t("currentStatus")}</small>
                <span className="citizen-page__status info">{statusText(detail.status)}</span>
              </div>
              <div className="full">
                <small>{t("grievance")}</small>
                <strong>{detail.title}</strong>
              </div>
              <div><small>{t("priority")}</small><strong>{detail.priority}</strong></div>
              <div><small>{t("submittedAt")}</small><strong>{formatDate(detail.submitted_at)}</strong></div>
              <div><small>{t("department")}</small><strong>{detail.department_name}</strong></div>
              <div><small>{t("location")}</small><strong>{detail.location_description || detail.taluka_name}</strong></div>
              <div><small>{t("category")}</small><strong>{detail.category}</strong></div>
              <div><small>{t("subcategory")}</small><strong>{detail.subcategory}</strong></div>
              <div><small>{t("sla")}</small><strong>{detail.sla_days} days</strong></div>
              <div><small>{t("lastUpdated")}</small><strong>{formatDate(detail.updated_at)}</strong></div>
              <div className="full">
                <small>{t("description")}</small>
                <p>{detail.description}</p>
              </div>
            </div>
          </section>

          {detail.resolution && (
            <section className="citizen-page__card" style={{ marginTop: 18 }}>
              <h2>{t("resolution")}</h2>
              <p>{detail.resolution.public_resolution_summary}</p>
              <small>{formatDate(detail.resolution.resolved_at)}</small>
            </section>
          )}

          {detail.available_actions.length > 0 && detail.resolution && (
            <section className="citizen-page__card" style={{ marginTop: 18 }}>
              <h2>{t("availableActions")}</h2>
              <div className="citizen-page__actions">
                {detail.available_actions.includes("CONFIRM_RESOLUTION") && (
                  <button
                    type="button"
                    className="citizen-page__button"
                    onClick={() => setActionMode("CONFIRM_RESOLUTION")}
                  >
                    <CheckCircle2 size={17} />{t("confirmResolution")}
                  </button>
                )}
                {detail.available_actions.includes("DISPUTE_RESOLUTION") && (
                  <button
                    type="button"
                    className="citizen-page__button secondary"
                    onClick={() => setActionMode("DISPUTE_RESOLUTION")}
                  >
                    {t("disputeResolution")}
                  </button>
                )}
                {detail.available_actions.includes("REOPEN_CLOSED_GRIEVANCE") && (
                  <button
                    type="button"
                    className="citizen-page__button secondary"
                    onClick={() => setActionMode("REOPEN_CLOSED_GRIEVANCE")}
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
                      onClick={() => setActionMode(null)}
                    >
                      {t("backToGrievances")}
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
              {actionMessage && <p role="status">{actionMessage}</p>}
            </section>
          )}

          <section className="citizen-page__card" style={{ marginTop: 18 }}>
            <h2>{t("timelineTitle")}</h2>
            {timeline.length === 0 ? (
              <p>{t("noTimeline")}</p>
            ) : (
              <ol className="citizen-page__timeline">
                {timeline.map((event) => (
                  <li key={event.event_id}>
                    <span className="citizen-page__timeline-dot">
                      <CheckCircle2 size={15} />
                    </span>
                    <div>
                      <strong>{statusText(event.new_status)}</strong>
                      <small>{formatDate(event.occurred_at)} · {event.actor_type}</small>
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
