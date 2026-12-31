import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminFollowups() {
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "followups", page],
    queryFn: () => adminApi.listFollowups({ page, page_size: 25 }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E05 &bull; SILENT CITIZENS &amp; CONNECTIVITY</div>
          <h1>Citizen Follow-ups</h1>
          <p>Silence never triggers automatic closure or acceptance. Monitor pending responses, reminders, and human review cases.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {d && !d.table_available && (
        <div className="admin-alert warning">
          <span>Extension 05 table (`app.citizen_followups`, Migration 016) is not yet available in this database.</span>
        </div>
      )}

      <div className="admin-alert info">
        <span>
          <strong>Human Intervention Queue:</strong> {d?.human_intervention_count ?? 0} follow-up(s) awaiting manual outreach.
        </span>
      </div>

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading follow-ups...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No citizen follow-ups recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance</th>
                  <th>Type</th>
                  <th>Status</th>
                  <th>Urgency</th>
                  <th>Reminders</th>
                  <th>Last Reminder</th>
                  <th>Next Reminder</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((f) => (
                  <tr key={f.followup_id}>
                    <td><Link className="admin-mono" to={`/admin/grievances/${f.grievance_id}`}>{f.tracking_number || f.grievance_id.slice(0, 8)}</Link></td>
                    <td>{humanizeEnum(f.followup_type)}</td>
                    <td><span className={`admin-badge ${statusBadgeTone(f.status)}`}>{humanizeEnum(f.status)}</span></td>
                    <td><span className={`admin-badge ${f.urgency_level === "CRITICAL" ? "red" : f.urgency_level === "ELEVATED" ? "amber" : "slate"}`}>{f.urgency_level}</span></td>
                    <td>{f.reminder_count} / {f.maximum_reminders}</td>
                    <td>{formatAdminDateTime(f.last_reminder_at)}</td>
                    <td>{formatAdminDateTime(f.next_reminder_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {d && d.total_pages > 1 && (
          <div className="admin-pagination">
            <span>Page {d.page} of {d.total_pages}</span>
            <div style={{ display: "flex", gap: 8 }}>
              <button type="button" className="admin-btn compact" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
              <button type="button" className="admin-btn compact" disabled={page >= d.total_pages} onClick={() => setPage((p) => p + 1)}>Next</button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
