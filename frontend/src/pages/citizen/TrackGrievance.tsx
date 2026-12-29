import { useState } from "react";
import { CheckCircle2, Search } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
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
      const [timelineResponse] = await Promise.all([
        citizenApi.getTimeline(response.data.grievance_id, {
          page: 1,
          page_size: 100,
        }),
      ]);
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

      <form className="citizen-page__card" onSubmit={handleTrack}>
        <div className="citizen-page__tracking">
          <label>
            {t("trackingLabel")}
            <input
              className="citizen-page__input"
              value={trackingNumber}
              onChange={(event) => setTrackingNumber(event.target.value)}
              placeholder={t("trackingPlaceholder")}
              autoComplete="off"
            />
          </label>
          <button type="submit" className="citizen-page__button" disabled={loading}>
            <Search size={17} />
            {loading ? t("trackingLoading") : t("trackButton")}
          </button>
        </div>
        <p>{t("trackHint")}</p>
        <Link to="/citizen/grievances" className="citizen-page__back">
          {t("myGrievances")}
        </Link>
      </form>

      {error && <div className="citizen-page__alert" role="alert">{error}</div>}

      {empty && !loading && !error && (
        <div className="citizen-page__card citizen-page__empty">
          <Search size={28} />
          <strong>{t("trackingEmpty")}</strong>
        </div>
      )}

      {detail && (
        <>
          <section className="citizen-page__card" style={{ marginTop: 18 }}>
            <div className="citizen-page__detail-grid">
              <div><small>{t("reference")}</small><strong>{detail.tracking_number}</strong></div>
              <div><small>{t("currentStatus")}</small><span className="citizen-page__status info">{statusText(detail.status)}</span></div>
              <div className="full"><small>{t("grievance")}</small><strong>{detail.title}</strong></div>
              <div><small>{t("department")}</small><strong>{detail.department_name}</strong></div>
              <div><small>{t("location")}</small><strong>{detail.location_description || detail.taluka_name}</strong></div>
              <div><small>{t("priority")}</small><strong>{detail.priority}</strong></div>
              <div><small>{t("lastUpdated")}</small><strong>{formatDate(detail.updated_at)}</strong></div>
            </div>
          </section>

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
