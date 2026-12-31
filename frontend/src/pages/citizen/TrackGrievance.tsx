import { useState } from "react";
import { ArrowRight, CheckCircle2, Search } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import PriorityBadge from "../../components/citizen/PriorityBadge";
import SpeakButton from "../../components/citizen/SpeakButton";
import StateNotice from "../../components/citizen/StateNotice";
import StatusBadge from "../../components/citizen/StatusBadge";
import {
  citizenApi,
  type CitizenGrievanceDetail,
  type CitizenTimelineEvent,
  type GrievanceStatus,
} from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";

const trackingPattern = /^NYAY-[0-9]{4}-[A-Z0-9]{12}$/;

export default function TrackGrievance() {
  const { language, t } = useLanguage();
  const [trackingNumber, setTrackingNumber] = useState("");
  const [detail, setDetail] = useState<CitizenGrievanceDetail | null>(null);
  const [timeline, setTimeline] = useState<CitizenTimelineEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [empty, setEmpty] = useState(true);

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

  async function handleTrack(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const clean = trackingNumber.trim().toLocaleUpperCase();
    setError("");
    setDetail(null);
    setTimeline([]);
    setEmpty(false);

    if (!trackingPattern.test(clean)) {
      setError(t("trackingInvalid"));
      return;
    }

    setLoading(true);
    try {
      const response = await citizenApi.trackGrievance(clean);
      const timelineResponse = await citizenApi.getTimeline(
        response.data.grievance_id,
        { page: 1, page_size: 100 },
      );
      setDetail(response.data);
      setTimeline(
        [...timelineResponse.data.items].sort(
          (a, b) => a.event_sequence - b.event_sequence,
        ),
      );
    } catch (caught: unknown) {
      const status =
        typeof caught === "object" &&
        caught !== null &&
        "response" in caught &&
        typeof caught.response === "object" &&
        caught.response !== null &&
        "status" in caught.response
          ? caught.response.status
          : undefined;
      setError(status === 404 ? t("trackingNotFound") : t("trackingError"));
    } finally {
      setLoading(false);
    }
  }

  return (
    <CitizenPageShell active="track">
      <section className="citizen-page__heading">
        <h1>{t("trackingTitle")}</h1>
        <p>{t("trackingSubtitle")}</p>
      </section>

      <form className="citizen-page__card" onSubmit={handleTrack} noValidate>
        <div className="citizen-page__tracking">
          <label htmlFor="tracking-number-input">
            {t("trackingLabel")}
            <input
              id="tracking-number-input"
              className="citizen-page__input"
              value={trackingNumber}
              onChange={(event) => setTrackingNumber(event.target.value)}
              placeholder={t("trackingPlaceholder")}
              autoComplete="off"
              aria-invalid={Boolean(error)}
            />
          </label>
          <button type="submit" className="citizen-page__button" disabled={loading}>
            <Search size={17} aria-hidden="true" />
            {loading ? t("trackingLoading") : t("trackButton")}
          </button>
        </div>
        <p className="citizen-profile-note">{t("trackHint")} {t("trackAuthHint")}</p>
        <div style={{ marginTop: 12 }}>
          <Link to="/citizen/grievances" className="citizen-page__back" style={{ marginBottom: 0 }}>
            {t("myGrievances")}
          </Link>
        </div>
      </form>

      {error && (
        <div className="citizen-section-gap">
          <StateNotice variant="error" message={error} />
        </div>
      )}

      {loading && (
        <div className="citizen-section-gap">
          <StateNotice variant="loading" message={t("trackingLoading")} />
        </div>
      )}

      {empty && !loading && !error && (
        <div className="citizen-section-gap">
          <StateNotice variant="empty" message={t("trackingEmpty")} />
        </div>
      )}

      {detail && (
        <>
          <section className="citizen-page__card citizen-section-gap">
            <div className="citizen-page__detail-grid">
              <div>
                <small>{t("reference")}</small>
                <strong className="citizen-mono">{detail.tracking_number}</strong>
              </div>
              <div>
                <small>{t("currentStatus")}</small>
                <StatusBadge status={detail.status} overdue={detail.is_overdue} />
              </div>
              <div className="full"><small>{t("grievance")}</small><strong>{detail.title}</strong></div>
              <div><small>{t("department")}</small><strong>{detail.department_name}</strong></div>
              <div><small>{t("location")}</small><strong>{detail.location_description || detail.taluka_name}</strong></div>
              <div>
                <small>{t("priority")}</small>
                <PriorityBadge priority={detail.priority} />
              </div>
              <div><small>{t("lastUpdated")}</small><strong>{formatDate(detail.updated_at)}</strong></div>
            </div>
            <div className="citizen-shell-actions" style={{ alignItems: "center", flexWrap: "wrap", gap: 10 }}>
              <SpeakButton
                showVoiceSelector
                language={language}
                text={[
                  `${t("reference")}: ${detail.tracking_number}.`,
                  `${t("currentStatus")}: ${statusText(detail.status)}${detail.is_overdue ? " (Overdue)" : ""}.`,
                  `${t("department")}: ${detail.department_name}.`,
                  `${t("priority")}: ${detail.priority}.`,
                  `${t("location")}: ${detail.location_description || detail.taluka_name}.`,
                  `${t("lastUpdated")}: ${formatDate(detail.updated_at)}.`,
                  timeline.length > 0
                    ? `${t("timelineTitle")}: ${statusText(timeline[timeline.length - 1].new_status)} (${actorText(timeline[timeline.length - 1].actor_type)}).`
                    : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
              />
              <Link
                to={`/citizen/grievance/${detail.grievance_id}`}
                className="citizen-page__button"
              >
                {t("viewDetails")}
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
            </div>
          </section>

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
