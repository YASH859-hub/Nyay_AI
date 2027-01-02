import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  BriefcaseBusiness,
  CheckCircle2,
  Clock3,
  FileText,
  RefreshCw,
  ShieldCheck,
  CircleAlert,
  ArrowUpRight,
  Activity,
  CalendarClock,
} from "lucide-react";
import { staffApi } from "../../api/staff";
import type {
  GrievanceStatus,
  StaffGrievanceQueueItem,
} from "../../api/staff";
import { useAuth } from "../../auth/AuthContext";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language, TranslationKey } from "../../i18n/translations";
import "./officer-dashboard.css";

const statusLabels: Record<GrievanceStatus, TranslationKey> = {
  SUBMITTED: "statusSubmitted",
  ASSIGNED: "statusAssigned",
  IN_PROGRESS: "statusInProgress",
  RESOLVED: "statusResolved",
  CLOSED: "statusClosed",
  REOPENED: "statusReopened",
};

function formatDate(value: string, language: Language) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";

  return new Intl.DateTimeFormat(language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(date);
}

function formatRemaining(seconds: number, t: (key: TranslationKey) => string) {
  if (seconds <= 0) return t("overdue");

  const hours = Math.floor(seconds / 3600);
  const days = Math.floor(hours / 24);

  if (days > 0) {
    return t("daysHoursRemaining")
      .replace("{days}", String(days))
      .replace("{hours}", String(hours % 24));
  }
  if (hours > 0) return t("hoursRemaining").replace("{hours}", String(hours));

  return t("minutesRemaining").replace(
    "{minutes}",
    String(Math.max(1, Math.floor(seconds / 60))),
  );
}

function getGreeting(t: (key: TranslationKey) => string) {
  const hour = new Date().getHours();
  if (hour < 12) return t("goodMorning");
  if (hour < 17) return t("goodAfternoon");
  return t("goodEvening");
}

export default function OfficerDashboard() {
  const { user } = useAuth();
  const { language, t } = useLanguage();

  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [resolvedClosedTotal, setResolvedClosedTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const loadDashboard = useCallback(async (background = false) => {
    if (background) setRefreshing(true);
    else setLoading(true);

    setError("");

    try {
      const [firstResponse, resolvedRes, closedRes] = await Promise.all([
        staffApi.getAssignedToMe({
          page: 1,
          page_size: 100,
        }),
        staffApi.getStaffQueue({ status: "RESOLVED", page: 1, page_size: 1 }).catch(() => null),
        staffApi.getStaffQueue({ status: "CLOSED", page: 1, page_size: 1 }).catch(() => null),
      ]);
      const firstData = firstResponse.data;
      const allItems = [...firstData.items];
      for (let page = 2; page <= firstData.total_pages; page += 1) {
        const response = await staffApi.getAssignedToMe({
          page,
          page_size: 100,
        });
        if (
          response.data.page !== page ||
          response.data.page_size !== 100 ||
          response.data.total_items !== firstData.total_items ||
          response.data.total_pages !== firstData.total_pages
        ) {
          setItems([]);
          setTotalItems(0);
          setError(t("incompleteAssignedRecordsError"));
          return;
        }
        allItems.push(...response.data.items);
      }

      if (allItems.length !== firstData.total_items) {
        setItems([]);
        setTotalItems(0);
        setError(t("incompleteAssignedRecordsError"));
        return;
      }
      setItems(allItems);
      setTotalItems(firstData.total_items);
      setResolvedClosedTotal(
        (resolvedRes?.data.total_items ?? 0) + (closedRes?.data.total_items ?? 0),
      );
    } catch {
      setItems([]);
      setTotalItems(0);
      setResolvedClosedTotal(0);
      setError(t("assignedQueueLoadError"));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [t]);

  useEffect(() => {
    void Promise.resolve().then(() => loadDashboard());
  }, [loadDashboard]);

  const metrics = useMemo(() => {
    const pending = items.filter(
      (item) => item.status === "ASSIGNED" || item.status === "SUBMITTED"
    ).length;

    const inProgress = items.filter(
      (item) => item.status === "IN_PROGRESS"
    ).length;

    const resolved = Math.max(
      resolvedClosedTotal,
      items.filter(
        (item) => item.status === "RESOLVED" || item.status === "CLOSED"
      ).length,
    );

    const overdue = items.filter((item) => item.is_overdue).length;

    const dueSoon = items.filter(
      (item) => !item.is_overdue &&
        item.remaining_seconds > 0 &&
        item.remaining_seconds <= 86400
    ).length;

    const withinSla = items.length - overdue - dueSoon;

    return { pending, inProgress, resolved, overdue, dueSoon, withinSla };
  }, [items, resolvedClosedTotal]);

  const urgentItems = useMemo(
    () =>
      [...items]
        .filter((item) => item.is_overdue || item.remaining_seconds <= 86400)
        .sort((a, b) => a.remaining_seconds - b.remaining_seconds)
        .slice(0, 4),
    [items]
  );

  const visibleItems = useMemo(
    () =>
      [...items].sort((a, b) => {
        if (a.is_overdue !== b.is_overdue) {
          return Number(b.is_overdue) - Number(a.is_overdue);
        }
        return a.remaining_seconds - b.remaining_seconds;
      }),
    [items]
  );

  const officerName = user?.display_name?.trim() || t("departmentOfficer");

  const firstName = officerName.split(" ")[0];

  const slaWidth = (value: number) =>
    items.length ? `${(value / items.length) * 100}%` : "0%";

  return (
    <main className="officer-dashboard">
      <section className="od-welcome">
        <div className="od-welcome-copy">
          <div className="officer-eyebrow">{t("workspaceLabel")}</div>
          <h1>{getGreeting(t)}, {firstName}</h1>
          <p>
            {t("officerDashboardIntro")}
          </p>
          <div className="od-welcome-meta">
            <span><ShieldCheck size={14} /> {t("secureOfficerWorkspace")}</span>
            <span><Activity size={14} /> {t("liveGrievanceRecords")}</span>
          </div>
        </div>

        <button
          className="officer-refresh-button od-refresh"
          type="button"
          onClick={() => void loadDashboard(true)}
          disabled={loading || refreshing}
        >
          <RefreshCw size={15} className={refreshing ? "is-spinning" : ""} />
          {refreshing ? t("refreshingData") : t("refreshData")}
        </button>
      </section>

      {error && (
        <div className="officer-error" role="alert">
          <AlertCircle size={18} />
          <span>{error}</span>
          <button type="button" onClick={() => void loadDashboard()}>
            {t("retry")}
          </button>
        </div>
      )}

      <section className="officer-metric-grid" aria-label={t("grievanceOverview")}>
        <article className="officer-metric-card od-metric od-metric-navy">
          <div className="officer-metric-top">
            <span>{t("totalAssigned")}</span>
            <span className="officer-metric-icon navy">
              <BriefcaseBusiness size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : totalItems}
          </div>
          <div className="officer-metric-foot">{t("assignedToAccount")}</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-amber">
          <div className="officer-metric-top">
            <span>{t("pendingReview")}</span>
            <span className="officer-metric-icon amber">
              <FileText size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.pending}
          </div>
          <div className="officer-metric-foot">{t("awaitingActionLoadedList")}</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-teal">
          <div className="officer-metric-top">
            <span>{t("inProgress")}</span>
            <span className="officer-metric-icon teal">
              <Clock3 size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.inProgress}
          </div>
          <div className="officer-metric-foot">{t("activeCasesLoadedList")}</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-green">
          <div className="officer-metric-top">
            <span>{t("resolved")}</span>
            <span className="officer-metric-icon green">
              <CheckCircle2 size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.resolved}
          </div>
          <div className="officer-metric-foot">{t("resolvedClosedLoadedList")}</div>
        </article>
      </section>

      <div className="officer-dashboard-columns od-dashboard-columns">
        <section className="officer-panel officer-queue-panel od-queue-panel">
          <div className="officer-panel-heading od-panel-heading">
            <div>
              <div className="od-section-kicker">{t("yourWorkload")}</div>
              <h2>{t("assignedGrievances")}</h2>
              <p>{t("assignedAccountCases")}</p>
            </div>
            <div className="od-record-badge">
              {loading ? t("loading") : `${items.length} ${t("loaded")}`}
            </div>
          </div>

          {loading ? (
            <div className="officer-table-loading">
              <span className="officer-loader" />
              {t("loadingAssignedGrievances")}
            </div>
          ) : !error && visibleItems.length === 0 ? (
            <div className="officer-empty-state od-empty-state">
              <div className="officer-empty-icon">
                <CheckCircle2 size={24} />
              </div>
              <h3>{t("noAssignedGrievances")}</h3>
              <p>
                {t("assignedWorkloadEmpty")}
              </p>
            </div>
          ) : (
            <div className="officer-table-wrap">
              <table className="officer-table od-table">
                <thead>
                  <tr>
                    <th>{t("referenceId")}</th>
                    <th>{t("grievance")}</th>
                    <th>{t("priority")}</th>
                    <th>{t("status")}</th>
                    <th>{t("slaDeadline")}</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleItems.map((item) => (
                    <tr key={item.grievance_id}>
                      <td>
                        <span className="officer-reference">
                          {item.tracking_number}
                        </span>
                      </td>
                      <td>
                        <div className="officer-complaint-title">
                          {item.content_redacted
                            ? t("restrictedGrievance")
                            : item.title || t("untitledGrievance")}
                        </div>
                        <div className="officer-complaint-location">
                          {item.taluka_name}
                        </div>
                      </td>
                      <td>
                        <span
                          className={`officer-priority priority-${item.priority.toLowerCase()}`}
                        >
                          {item.priority}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`officer-status status-${item.status.toLowerCase()}`}
                        >
                          {t(statusLabels[item.status])}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`officer-sla ${
                            item.is_overdue ? "sla-overdue" : ""
                          }`}
                        >
                          {formatRemaining(item.remaining_seconds, t)}
                        </span>
                        <div className="od-date-subtext">
                          {t("dueDateLabel")} {formatDate(item.sla_due_at, language)}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {!loading && totalItems > items.length && (
            <div className="officer-table-note">
              {t("showingAssignedOf").replace("{loaded}", String(items.length)).replace("{total}", String(totalItems))}
            </div>
          )}

          {!loading && !error && (
            <div className="od-queue-footer">
              <span>{t("prioritizedSlaUrgency")}</span>
              <span>{t("maxRecordsDisplayed")}</span>
            </div>
          )}
        </section>

        <aside className="officer-dashboard-aside od-aside">
          <section className="officer-panel officer-sla-panel od-sla-panel">
            <div className="officer-panel-heading od-panel-heading">
              <div>
                <div className="od-section-kicker">{t("serviceLevel")}</div>
                <h2>{t("slaOverview")}</h2>
                <p>{t("basedOnLoadedGrievances")}</p>
              </div>
              <Clock3 size={19} className="officer-heading-icon" />
            </div>

            <div className="od-sla-total">
              <span>{t("monitoredCases")}</span>
              <strong>{loading ? "—" : items.length}</strong>
            </div>

            <div className="od-sla-stacked-track" aria-label="SLA distribution">
              <span className="od-sla-within" style={{ width: loading ? "0%" : slaWidth(metrics.withinSla) }} />
              <span className="od-sla-soon" style={{ width: loading ? "0%" : slaWidth(metrics.dueSoon) }} />
              <span className="od-sla-overdue" style={{ width: loading ? "0%" : slaWidth(metrics.overdue) }} />
            </div>

            <div className="od-sla-legend">
              <div><i className="od-dot dot-within" /><span>{t("withinSla")}</span></div>
              <strong>{loading ? "—" : metrics.withinSla}</strong>
            </div>
            <div className="od-sla-legend">
              <div><i className="od-dot dot-soon" /><span>{t("dueSoon")}</span></div>
              <strong>{loading ? "—" : metrics.dueSoon}</strong>
            </div>
            <div className="od-sla-legend">
              <div><i className="od-dot dot-overdue" /><span>{t("overdue")}</span></div>
              <strong className="od-overdue-number">{loading ? "—" : metrics.overdue}</strong>
            </div>
          </section>

          <section className="officer-panel officer-alert-panel od-alert-panel">
            <div className="officer-panel-heading od-panel-heading">
              <div>
                <div className="od-section-kicker">{t("priorityMonitor")}</div>
                <h2>{t("attentionRequired")}</h2>
                <p>{t("approachingOrPastSla")}</p>
              </div>
              <CircleAlert size={19} className="officer-heading-icon" />
            </div>

            {loading ? (
              <div className="officer-aside-loading">{t("loadingCases")}</div>
            ) : urgentItems.length === 0 ? (
              <div className="officer-no-alerts">
                <ShieldCheck size={19} />
                <span>{t("noImmediateSlaAlerts")}</span>
              </div>
            ) : (
              <div className="officer-alert-list">
                {urgentItems.map((item) => (
                  <article
                    className={`officer-alert-item ${
                      item.is_overdue ? "alert-danger" : "alert-warning"
                    }`}
                    key={item.grievance_id}
                  >
                    <div className="officer-alert-meta">
                      <span>{item.tracking_number}</span>
                      <strong>
                        {item.is_overdue
                          ? t("overdue")
                          : formatRemaining(item.remaining_seconds, t)}
                      </strong>
                    </div>
                    <p>
                      {item.content_redacted
                        ? t("restrictedGrievance")
                        : item.title || t("untitledGrievance")}
                    </p>
                  </article>
                ))}
              </div>
            )}
          </section>

          <section className="od-priority-note">
            <div className="od-priority-note-icon">
              <CalendarClock size={19} />
            </div>
            <div>
              <strong>{t("reviewApproachingDeadlines")}</strong>
              <p>
                {t("prioritizeShortestSla")}
              </p>
            </div>
            <ArrowUpRight size={16} className="od-note-arrow" />
          </section>
        </aside>
      </div>

      <footer className="officer-dashboard-footer od-dashboard-footer">
        <span>Nyay Saathi · {t("officerPortal")}</span>
        <span>{t("operationalMetricsLoaded")}</span>
      </footer>
    </main>
  );
}
