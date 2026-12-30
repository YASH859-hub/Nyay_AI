import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity, AlertTriangle, ArrowDownToLine, ArrowUpRight,
  BarChart3, CheckCircle2, Clock3, FileText, RefreshCw,
  ShieldCheck, TrendingUp, Users, Layers3
} from "lucide-react";
import {
  staffApi,
  type StaffGrievanceQueueItem,
  type GrievanceStatus,
  type GrievancePriority
} from "../../api/staff";
import "./reports-analytics.css";

const statusLabels: Record<GrievanceStatus, string> = {
  SUBMITTED: "Submitted",
  ASSIGNED: "Assigned",
  IN_PROGRESS: "In progress",
  RESOLVED: "Resolved",
  CLOSED: "Closed",
  REOPENED: "Reopened",
};

const priorityLabels: Record<GrievancePriority, string> = {
  LOW: "Low",
  MEDIUM: "Medium",
  HIGH: "High",
  CRITICAL: "Critical",
};

const statusColors: Record<GrievanceStatus, string> = {
  SUBMITTED: "#94a3b8",
  ASSIGNED: "#3b82f6",
  IN_PROGRESS: "#0d9488",
  RESOLVED: "#16a34a",
  CLOSED: "#64748b",
  REOPENED: "#d97706",
};

const priorityColors: Record<GrievancePriority, string> = {
  LOW: "#94a3b8",
  MEDIUM: "#3b82f6",
  HIGH: "#f59e0b",
  CRITICAL: "#ef4444",
};

function formatNumber(value: number) {
  return new Intl.NumberFormat("en-IN").format(value);
}

function DonutChart({
  data,
}: {
  data: { label: string; value: number; color: string }[];
}) {
  const total = data.reduce((sum, item) => sum + item.value, 0);

  if (!total) {
    return (
      <div className="ra-donut-empty">
        <div className="ra-donut-circle">
          <span>0</span>
          <small>Records</small>
        </div>
      </div>
    );
  }

  const segments = data.reduce<
    { label: string; color: string; length: number; offset: number }[]
  >((acc, item) => {
    const length = (item.value / total) * 389.56;
    const prev = acc[acc.length - 1];
    const currentOffset = prev ? prev.offset + prev.length : 0;
    acc.push({ label: item.label, color: item.color, length, offset: currentOffset });
    return acc;
  }, []);

  return (
    <div className="ra-donut-layout">
      <div className="ra-donut-visual">
        <svg viewBox="0 0 160 160" role="img" aria-label="Grievance status distribution">
          <circle cx="80" cy="80" r="62" fill="none" stroke="#edf1f6" strokeWidth="18" />
          {segments.map((seg) => (
            <circle
              key={seg.label}
              cx="80"
              cy="80"
              r="62"
              fill="none"
              stroke={seg.color}
              strokeWidth="18"
              strokeDasharray={`${seg.length} ${389.56 - seg.length}`}
              strokeDashoffset={-seg.offset}
              transform="rotate(-90 80 80)"
              strokeLinecap="butt"
              className="ra-donut-segment"
            />
          ))}
        </svg>
        <div className="ra-donut-center">
          <strong>{formatNumber(total)}</strong>
          <span>Total records</span>
        </div>
      </div>
      <div className="ra-chart-legend">
        {data.map((item) => (
          <div className="ra-legend-item" key={item.label}>
            <span className="ra-legend-dot" style={{ background: item.color }} />
            <span>{item.label}</span>
            <strong>{item.value}</strong>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function ReportsAnalytics() {
  const [records, setRecords] = useState<StaffGrievanceQueueItem[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [priorityFilter, setPriorityFilter] = useState("ALL");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const firstResponse = await staffApi.getStaffQueue({
        page: 1,
        page_size: 100,
      });
      let allRecords = [...firstResponse.data.items];
      const totalPages = Math.max(1, firstResponse.data.total_pages);

      if (totalPages > 1) {
        const remaining = await Promise.all(
          Array.from({ length: totalPages - 1 }, (_, index) =>
            staffApi.getStaffQueue({
              page: index + 2,
              page_size: 100,
            }),
          ),
        );
        allRecords = [
          ...allRecords,
          ...remaining.flatMap((response) => response.data.items),
        ];
      }

      setRecords(allRecords);
      setTotalItems(firstResponse.data.total_items);
      setLastUpdated(new Date());
    } catch {
      setError("Analytics data could not be loaded. Please try again.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void Promise.resolve().then(loadData);
  }, [loadData]);

  const filtered = useMemo(() => records.filter((item) => {
    const submitted = new Date(item.submitted_at).getTime();
    if (statusFilter !== "ALL" && item.status !== statusFilter) return false;
    if (priorityFilter !== "ALL" && item.priority !== priorityFilter) return false;
    if (dateFrom && submitted < new Date(`${dateFrom}T00:00:00`).getTime()) return false;
    if (dateTo && submitted > new Date(`${dateTo}T23:59:59`).getTime()) return false;
    return true;
  }), [records, statusFilter, priorityFilter, dateFrom, dateTo]);

  const statusData = useMemo(() =>
    (Object.keys(statusLabels) as GrievanceStatus[]).map((status) => ({
      label: statusLabels[status],
      value: filtered.filter((item) => item.status === status).length,
      color: statusColors[status],
    })).filter((item) => item.value > 0),
  [filtered]);

  const priorityData = useMemo(() =>
    (Object.keys(priorityLabels) as GrievancePriority[]).map((priority) => ({
      label: priorityLabels[priority],
      value: filtered.filter((item) => item.priority === priority).length,
      color: priorityColors[priority],
    })),
  [filtered]);

  const resolved = filtered.filter((item) =>
    item.status === "RESOLVED" || item.status === "CLOSED"
  ).length;
  const active = filtered.filter((item) =>
    item.status !== "RESOLVED" && item.status !== "CLOSED"
  ).length;
  const overdue = filtered.filter((item) => item.is_overdue).length;
  const critical = filtered.filter((item) => item.priority === "CRITICAL").length;
  const resolutionRate = filtered.length
    ? Math.round((resolved / filtered.length) * 100)
    : 0;

  const departmentData = useMemo(() => {
    const map = new Map<string, { name: string; total: number; resolved: number; overdue: number }>();
    filtered.forEach((item) => {
      const current = map.get(item.department_id) || {
        name: item.department_name,
        total: 0,
        resolved: 0,
        overdue: 0,
      };
      current.total += 1;
      if (item.status === "RESOLVED" || item.status === "CLOSED") current.resolved += 1;
      if (item.is_overdue) current.overdue += 1;
      map.set(item.department_id, current);
    });
    return [...map.values()].sort((a, b) => b.total - a.total).slice(0, 6);
  }, [filtered]);

  const trendData = useMemo(() => {
    const now = new Date();
    return Array.from({ length: 6 }, (_, index) => {
      const date = new Date(now.getFullYear(), now.getMonth() - (5 - index), 1);
      const next = new Date(date.getFullYear(), date.getMonth() + 1, 1);
      const value = filtered.filter((item) => {
        const submitted = new Date(item.submitted_at).getTime();
        return submitted >= date.getTime() && submitted < next.getTime();
      }).length;
      return {
        label: date.toLocaleDateString("en-IN", { month: "short" }),
        value,
      };
    });
  }, [filtered]);

  const maxTrend = Math.max(1, ...trendData.map((item) => item.value));

  function exportCsv() {
    const rows = [
      ["Tracking number", "Title", "Department", "Category", "Status", "Priority", "Submitted", "SLA overdue"],
      ...filtered.map((item) => [
        item.tracking_number,
        item.title || "",
        item.department_name,
        item.category,
        item.status,
        item.priority,
        item.submitted_at,
        item.is_overdue ? "Yes" : "No",
      ]),
    ];
    const csv = rows.map((row) =>
      row.map((value) => `"${String(value).replace(/"/g, '""')}"`).join(",")
    ).join("\r\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "nyay-saathi-analytics.csv";
    anchor.click();
    URL.revokeObjectURL(url);
  }

  function resetFilters() {
    setStatusFilter("ALL");
    setPriorityFilter("ALL");
    setDateFrom("");
    setDateTo("");
  }

  return (
    <section className="ra-page">
      <div className="ra-ambient ra-ambient-one" />
      <div className="ra-ambient ra-ambient-two" />

      <header className="ra-heading">
        <div>
          <div className="ra-eyebrow"><span /> OFFICER WORKSPACE / INSIGHTS</div>
          <h1>Reports & <span>Analytics</span></h1>
          <p>Operational intelligence and grievance performance at a glance.</p>
          <div className="ra-heading-meta">
            <ShieldCheck size={14} />
            <span>Authorised department records</span>
            <i />
            <span>{lastUpdated ? `Updated ${lastUpdated.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}` : "Awaiting data"}</span>
          </div>
        </div>
        <div className="ra-heading-actions">
          <button className="ra-button ra-button-secondary" onClick={() => void loadData()} disabled={loading}>
            <RefreshCw size={15} className={loading ? "ra-spin" : ""} />
            Refresh
          </button>
          <button className="ra-button ra-button-primary" onClick={exportCsv} disabled={!filtered.length}>
            <ArrowDownToLine size={16} />
            Export report
          </button>
        </div>
      </header>

      <div className="ra-insight-banner">
        <div className="ra-insight-icon"><Activity size={19} /></div>
        <div>
          <strong>Department performance overview</strong>
          <span>Analytics are calculated from the currently loaded records. They are not full-database aggregates.</span>
        </div>
        <div className="ra-banner-count">
          <strong>{formatNumber(filtered.length)}</strong>
          <span>Records analysed</span>
        </div>
      </div>

      {error && <div className="ra-error"><AlertTriangle size={18} />{error}</div>}

      <div className="ra-section-heading">
        <div>
          <span className="ra-section-kicker">PERFORMANCE SNAPSHOT</span>
          <h2>Grievance overview</h2>
        </div>
        <span className="ra-section-caption">Based on filtered records</span>
      </div>

      <div className="ra-kpi-grid">
        <article className="ra-kpi-card ra-kpi-total">
          <div className="ra-kpi-top"><span>Total grievances</span><div><FileText size={19} /></div></div>
          <strong>{loading ? "—" : formatNumber(filtered.length)}</strong>
          <div className="ra-kpi-foot"><span className="ra-kpi-neutral"><Layers3 size={13} /> Loaded records</span><span>of {formatNumber(totalItems)} total</span></div>
          <div className="ra-kpi-glow" />
        </article>
        <article className="ra-kpi-card ra-kpi-resolved">
          <div className="ra-kpi-top"><span>Resolved & closed</span><div><CheckCircle2 size={19} /></div></div>
          <strong>{loading ? "—" : formatNumber(resolved)}</strong>
          <div className="ra-kpi-foot"><span className="ra-kpi-positive"><TrendingUp size={13} /> {resolutionRate}%</span><span>of loaded records</span></div>
          <div className="ra-kpi-glow" />
        </article>
        <article className="ra-kpi-card ra-kpi-active">
          <div className="ra-kpi-top"><span>Active grievances</span><div><Clock3 size={19} /></div></div>
          <strong>{loading ? "—" : formatNumber(active)}</strong>
          <div className="ra-kpi-foot"><span className="ra-kpi-blue"><Activity size={13} /> In workflow</span><span>not resolved / closed</span></div>
          <div className="ra-kpi-glow" />
        </article>
        <article className="ra-kpi-card ra-kpi-overdue">
          <div className="ra-kpi-top"><span>Overdue grievances</span><div><AlertTriangle size={19} /></div></div>
          <strong>{loading ? "—" : formatNumber(overdue)}</strong>
          <div className="ra-kpi-foot"><span className="ra-kpi-danger"><AlertTriangle size={13} /> SLA overdue</span><span>{critical} critical priority</span></div>
          <div className="ra-kpi-glow" />
        </article>
      </div>

      <div className="ra-section-heading ra-analysis-heading">
        <div>
          <span className="ra-section-kicker">DEEP DIVE</span>
          <h2>Understand the workload</h2>
        </div>
        <div className="ra-filter-reset">
          <span>{filtered.length} matching records</span>
          <button onClick={resetFilters}>Reset filters</button>
        </div>
      </div>

      <section className="ra-filter-panel">
        <div className="ra-filter-title"><BarChart3 size={17} /><strong>Analytics filters</strong><span>Refine the records shown below</span></div>
        <div className="ra-filter-fields">
          <label>Status<select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}><option value="ALL">All statuses</option>{Object.entries(statusLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          <label>Priority<select value={priorityFilter} onChange={(e) => setPriorityFilter(e.target.value)}><option value="ALL">All priorities</option>{Object.entries(priorityLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          <label>Submitted from<input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} /></label>
          <label>Submitted to<input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} /></label>
        </div>
      </section>

      <div className="ra-chart-grid">
        <article className="ra-panel ra-status-panel">
          <div className="ra-panel-heading">
            <div><span className="ra-panel-kicker">DISTRIBUTION</span><h3>Grievance status</h3><p>Current workflow breakdown</p></div>
            <span className="ra-panel-icon"><Layers3 size={18} /></span>
          </div>
          <DonutChart data={statusData} />
        </article>

        <article className="ra-panel ra-trend-panel">
          <div className="ra-panel-heading">
            <div><span className="ra-panel-kicker">SUBMISSION ACTIVITY</span><h3>Monthly grievance trend</h3><p>Submission volume by calendar month</p></div>
            <span className="ra-panel-icon ra-icon-teal"><TrendingUp size={18} /></span>
          </div>
          <div className="ra-trend-chart">
            <div className="ra-trend-ylabels"><span>{maxTrend}</span><span>{Math.round(maxTrend / 2)}</span><span>0</span></div>
            <div className="ra-trend-bars">
              {trendData.map((item, index) => (
                <div className="ra-trend-column" key={`${item.label}-${index}`}>
                  <div className="ra-trend-bar-area">
                    <span className="ra-trend-value">{item.value}</span>
                    <div className="ra-trend-bar" style={{ height: `${Math.max(item.value ? 8 : 2, (item.value / maxTrend) * 100)}%` }} />
                  </div>
                  <span className="ra-trend-month">{item.label}</span>
                </div>
              ))}
            </div>
          </div>
          <div className="ra-chart-note"><Activity size={14} /> Based on submission dates in loaded records</div>
        </article>

        <article className="ra-panel ra-priority-panel">
          <div className="ra-panel-heading">
            <div><span className="ra-panel-kicker">URGENCY PROFILE</span><h3>Priority distribution</h3><p>Grievances by assigned priority</p></div>
            <span className="ra-panel-icon ra-icon-amber"><AlertTriangle size={18} /></span>
          </div>
          <div className="ra-priority-list">
            {priorityData.map((item) => (
              <div className="ra-priority-row" key={item.label}>
                <div className="ra-priority-label"><span style={{ background: item.color }} />{item.label}<strong>{item.value}</strong></div>
                <div className="ra-progress-track"><div style={{ width: `${filtered.length ? (item.value / filtered.length) * 100 : 0}%`, background: item.color }} /></div>
              </div>
            ))}
          </div>
        </article>
      </div>

      <section className="ra-panel ra-department-panel">
        <div className="ra-panel-heading">
          <div><span className="ra-panel-kicker">WORKLOAD DISTRIBUTION</span><h3>Department performance</h3><p>Department-level records within the current result set</p></div>
          <span className="ra-panel-icon"><Users size={18} /></span>
        </div>
        {departmentData.length ? (
          <div className="ra-department-table-wrap">
            <table className="ra-department-table">
              <thead><tr><th>Department</th><th>Records</th><th>Resolved / closed</th><th>Overdue</th><th>Resolution share</th></tr></thead>
              <tbody>
                {departmentData.map((department) => (
                  <tr key={department.name}>
                    <td><strong>{department.name}</strong></td>
                    <td>{department.total}</td>
                    <td><span className="ra-table-resolved"><CheckCircle2 size={14} />{department.resolved}</span></td>
                    <td><span className={department.overdue ? "ra-table-overdue" : "ra-table-clear"}>{department.overdue}</span></td>
                    <td><div className="ra-table-progress"><div><span style={{ width: `${department.total ? department.resolved / department.total * 100 : 0}%` }} /></div><strong>{Math.round(department.resolved / department.total * 100)}%</strong></div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <div className="ra-empty"><Users size={24} /><strong>No department records found</strong><span>Try changing your filters or refresh the data.</span></div>}
        <div className="ra-panel-foot">Showing up to 6 departments from the loaded records.</div>
      </section>

      <footer className="ra-footer">
        <div><ShieldCheck size={15} /><span>Nyay Saathi · Officer Analytics</span></div>
        <span>Operational data · Authorised access only</span>
      </footer>

      {loading && <div className="ra-loading-indicator"><span /> Updating analytics data…</div>}
      {!loading && records.length === 0 && !error && (
        <div className="ra-empty-state"><FileText size={22} /><strong>No grievance records available</strong><span>Analytics will appear when authorised records are available.</span></div>
      )}
      <span className="ra-sr-only"><ArrowUpRight /></span>
    </section>
  );
}

