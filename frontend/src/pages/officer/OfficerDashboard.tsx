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
import "./officer-dashboard.css";

type QueueResponse = {
  items: StaffGrievanceQueueItem[];
  total_items: number;
  total_pages: number;
};

const statusLabels: Record<GrievanceStatus, string> = {
  SUBMITTED: "Submitted",
  ASSIGNED: "Assigned",
  IN_PROGRESS: "In progress",
  RESOLVED: "Resolved",
  CLOSED: "Closed",
  REOPENED: "Reopened",
};

function formatDate(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";

  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(date);
}

function formatRemaining(seconds: number) {
  if (seconds <= 0) return "Overdue";

  const hours = Math.floor(seconds / 3600);
  const days = Math.floor(hours / 24);

  if (days > 0) return `${days}d ${hours % 24}h`;
  if (hours > 0) return `${hours}h remaining`;

  return `${Math.max(1, Math.floor(seconds / 60))}m remaining`;
}

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

export default function OfficerDashboard() {
  const { user } = useAuth();

  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const loadDashboard = useCallback(async (background = false) => {
    if (background) setRefreshing(true);
    else setLoading(true);

    setError("");

    try {
      const firstResponse = await staffApi.getAssignedToMe({
        page: 1,
        page_size: 100,
      });
      const firstData = firstResponse.data as QueueResponse;
      let allItems = [...(firstData.items ?? [])];
      const totalPages = Math.max(1, firstData.total_pages ?? 1);

      if (totalPages > 1) {
        const remaining = await Promise.all(
          Array.from({ length: totalPages - 1 }, (_, index) =>
            staffApi.getAssignedToMe({
              page: index + 2,
              page_size: 100,
            }),
          ),
        );
        allItems = [
          ...allItems,
          ...remaining.flatMap((response) =>
            (response.data as QueueResponse).items ?? [],
          ),
        ];
      }

      setItems(allItems);
      setTotalItems(firstData.total_items ?? allItems.length);
    } catch {
      setError(
        "Unable to load assigned grievances. Please check your connection and try again."
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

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

    const resolved = items.filter(
      (item) => item.status === "RESOLVED" || item.status === "CLOSED"
    ).length;

    const overdue = items.filter((item) => item.is_overdue).length;

    const dueSoon = items.filter(
      (item) => !item.is_overdue &&
        item.remaining_seconds > 0 &&
        item.remaining_seconds <= 86400
    ).length;

    const withinSla = items.length - overdue - dueSoon;

    return { pending, inProgress, resolved, overdue, dueSoon, withinSla };
  }, [items]);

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

  const officerName = user?.display_name?.trim() || "Officer";

  const firstName = officerName.split(" ")[0];

  const slaWidth = (value: number) =>
    items.length ? `${(value / items.length) * 100}%` : "0%";

  return (
    <main className="officer-dashboard">
      <section className="od-welcome">
        <div className="od-welcome-copy">
          <div className="officer-eyebrow">OFFICER WORKSPACE</div>
          <h1>{getGreeting()}, {firstName}</h1>
          <p>
            Here is your assigned grievance overview and current workload.
          </p>
          <div className="od-welcome-meta">
            <span><ShieldCheck size={14} /> Secure officer workspace</span>
            <span><Activity size={14} /> Live grievance records</span>
          </div>
        </div>

        <button
          className="officer-refresh-button od-refresh"
          type="button"
          onClick={() => void loadDashboard(true)}
          disabled={loading || refreshing}
        >
          <RefreshCw size={15} className={refreshing ? "is-spinning" : ""} />
          {refreshing ? "Refreshing..." : "Refresh data"}
        </button>
      </section>

      {error && (
        <div className="officer-error" role="alert">
          <AlertCircle size={18} />
          <span>{error}</span>
          <button type="button" onClick={() => void loadDashboard()}>
            Retry
          </button>
        </div>
      )}

      <section className="officer-metric-grid" aria-label="Grievance overview">
        <article className="officer-metric-card od-metric od-metric-navy">
          <div className="officer-metric-top">
            <span>Total assigned</span>
            <span className="officer-metric-icon navy">
              <BriefcaseBusiness size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : totalItems}
          </div>
          <div className="officer-metric-foot">Assigned to your account</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-amber">
          <div className="officer-metric-top">
            <span>Pending review</span>
            <span className="officer-metric-icon amber">
              <FileText size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.pending}
          </div>
          <div className="officer-metric-foot">Awaiting your action · Loaded list</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-teal">
          <div className="officer-metric-top">
            <span>In progress</span>
            <span className="officer-metric-icon teal">
              <Clock3 size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.inProgress}
          </div>
          <div className="officer-metric-foot">Active cases · Loaded list</div>
        </article>

        <article className="officer-metric-card od-metric od-metric-green">
          <div className="officer-metric-top">
            <span>Resolved</span>
            <span className="officer-metric-icon green">
              <CheckCircle2 size={19} />
            </span>
          </div>
          <div className="officer-metric-value">
            {loading ? "—" : metrics.resolved}
          </div>
          <div className="officer-metric-foot">Resolved or closed · Loaded list</div>
        </article>
      </section>

      <div className="officer-dashboard-columns od-dashboard-columns">
        <section className="officer-panel officer-queue-panel od-queue-panel">
          <div className="officer-panel-heading od-panel-heading">
            <div>
              <div className="od-section-kicker">YOUR WORKLOAD</div>
              <h2>Assigned grievances</h2>
              <p>Cases currently assigned to your officer account.</p>
            </div>
            <div className="od-record-badge">
              {loading ? "Loading..." : `${items.length} loaded`}
            </div>
          </div>

          {loading ? (
            <div className="officer-table-loading">
              <span className="officer-loader" />
              Loading assigned grievances...
            </div>
          ) : !error && visibleItems.length === 0 ? (
            <div className="officer-empty-state od-empty-state">
              <div className="officer-empty-icon">
                <CheckCircle2 size={24} />
              </div>
              <h3>No assigned grievances</h3>
              <p>
                Your assigned grievance workload will appear here when cases
                are assigned to your account.
              </p>
            </div>
          ) : (
            <div className="officer-table-wrap">
              <table className="officer-table od-table">
                <thead>
                  <tr>
                    <th>Reference ID</th>
                    <th>Grievance</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>SLA deadline</th>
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
                            ? "Restricted grievance"
                            : item.title || "Untitled grievance"}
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
                          {statusLabels[item.status]}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`officer-sla ${
                            item.is_overdue ? "sla-overdue" : ""
                          }`}
                        >
                          {formatRemaining(item.remaining_seconds)}
                        </span>
                        <div className="od-date-subtext">
                          Due {formatDate(item.sla_due_at)}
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
              Showing {items.length} of {totalItems} assigned grievances.
            </div>
          )}

          {!loading && !error && (
            <div className="od-queue-footer">
              <span>Prioritised by SLA urgency</span>
              <span>Maximum 50 records displayed</span>
            </div>
          )}
        </section>

        <aside className="officer-dashboard-aside od-aside">
          <section className="officer-panel officer-sla-panel od-sla-panel">
            <div className="officer-panel-heading od-panel-heading">
              <div>
                <div className="od-section-kicker">SERVICE LEVEL</div>
                <h2>SLA overview</h2>
                <p>Based on loaded grievances</p>
              </div>
              <Clock3 size={19} className="officer-heading-icon" />
            </div>

            <div className="od-sla-total">
              <span>Monitored cases</span>
              <strong>{loading ? "—" : items.length}</strong>
            </div>

            <div className="od-sla-stacked-track" aria-label="SLA distribution">
              <span className="od-sla-within" style={{ width: loading ? "0%" : slaWidth(metrics.withinSla) }} />
              <span className="od-sla-soon" style={{ width: loading ? "0%" : slaWidth(metrics.dueSoon) }} />
              <span className="od-sla-overdue" style={{ width: loading ? "0%" : slaWidth(metrics.overdue) }} />
            </div>

            <div className="od-sla-legend">
              <div><i className="od-dot dot-within" /><span>Within SLA</span></div>
              <strong>{loading ? "—" : metrics.withinSla}</strong>
            </div>
            <div className="od-sla-legend">
              <div><i className="od-dot dot-soon" /><span>Due soon</span></div>
              <strong>{loading ? "—" : metrics.dueSoon}</strong>
            </div>
            <div className="od-sla-legend">
              <div><i className="od-dot dot-overdue" /><span>Overdue</span></div>
              <strong className="od-overdue-number">{loading ? "—" : metrics.overdue}</strong>
            </div>
          </section>

          <section className="officer-panel officer-alert-panel od-alert-panel">
            <div className="officer-panel-heading od-panel-heading">
              <div>
                <div className="od-section-kicker">PRIORITY MONITOR</div>
                <h2>Attention required</h2>
                <p>Cases approaching or past SLA</p>
              </div>
              <CircleAlert size={19} className="officer-heading-icon" />
            </div>

            {loading ? (
              <div className="officer-aside-loading">Loading cases...</div>
            ) : urgentItems.length === 0 ? (
              <div className="officer-no-alerts">
                <ShieldCheck size={19} />
                <span>No immediate SLA alerts in the loaded list.</span>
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
                          ? "Overdue"
                          : formatRemaining(item.remaining_seconds)}
                      </strong>
                    </div>
                    <p>
                      {item.content_redacted
                        ? "Restricted grievance"
                        : item.title || "Untitled grievance"}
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
              <strong>Review approaching deadlines</strong>
              <p>
                Prioritise cases with the shortest remaining SLA time.
              </p>
            </div>
            <ArrowUpRight size={16} className="od-note-arrow" />
          </section>
        </aside>
      </div>

      <footer className="officer-dashboard-footer od-dashboard-footer">
        <span>Nyay Saathi · Officer Portal</span>
        <span>
          Operational metrics are calculated from the loaded grievance records.
        </span>
      </footer>
    </main>
  );
}
