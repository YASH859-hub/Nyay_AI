import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Flame, RefreshCw, ShieldAlert } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDate, humanizeEnum, priorityBadgeTone, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminEscalations() {
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "escalations", page],
    queryFn: () => adminApi.listEscalations({ page, page_size: 20 }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E07 &bull; ESCALATION &amp; REOPENING</div>
          <h1>Escalations &amp; SLA</h1>
          <p>Overdue, reopened, critical, and protected cases preserving original grievance IDs and SLA deadlines.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {d && (
        <section className="admin-kpi-grid">
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Overdue</span><span className="admin-kpi-icon red"><AlertTriangle size={16} /></span></div>
            <div className="admin-kpi-value">{d.overdue_count}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Reopened</span><span className="admin-kpi-icon amber"><RefreshCw size={16} /></span></div>
            <div className="admin-kpi-value">{d.reopened_count}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Critical Priority</span><span className="admin-kpi-icon red"><Flame size={16} /></span></div>
            <div className="admin-kpi-value">{d.critical_count}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Human Review</span><span className="admin-kpi-icon purple"><ShieldAlert size={16} /></span></div>
            <div className="admin-kpi-value">{d.human_review_count}</div>
          </div>
        </section>
      )}

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading escalations...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No escalated, overdue, or reopened grievances right now.</div>
        ) : (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Tracking #</th>
                    <th>Title</th>
                    <th>Department</th>
                    <th>Officer</th>
                    <th>Operational Signal</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>Original SLA</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {d!.items.map((g) => (
                    <tr key={g.grievance_id}>
                      <td className="admin-mono">{g.tracking_number}</td>
                      <td>{g.title}</td>
                      <td>{g.department_id}</td>
                      <td>{g.assigned_officer_name || "Unassigned"}</td>
                      <td><span className="admin-badge red">{humanizeEnum(g.escalation_level || "HUMAN_REVIEW")}</span></td>
                      <td><span className={`admin-badge ${priorityBadgeTone(g.priority)}`}>{g.priority}</span></td>
                      <td><span className={`admin-badge ${statusBadgeTone(g.status)}`}>{humanizeEnum(g.status)}</span></td>
                      <td style={{ color: g.is_overdue ? "#b42318" : undefined, fontWeight: 650 }}>{formatAdminDate(g.sla_due_at)}</td>
                      <td><Link className="admin-btn compact" to={`/admin/grievances/${g.grievance_id}`}>Review</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="admin-pagination">
              <span>Page {d!.page} of {d!.total_pages} ({d!.total_items} escalated)</span>
              <div style={{ display: "flex", gap: 8 }}>
                <button type="button" className="admin-btn compact" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
                <button type="button" className="admin-btn compact" disabled={page >= d!.total_pages} onClick={() => setPage((p) => p + 1)}>Next</button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
