import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { GitBranch, Lock, RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDate, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminTasks() {
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "tasks", page],
    queryFn: () => adminApi.listTasks({ page, page_size: 25 }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E03 &bull; MULTI-DEPARTMENT COORDINATION</div>
          <h1>Interdepartmental Tasks</h1>
          <p>Monitor linked task DAGs, blocked prerequisites, transfer-loop locks, and senior intervention flags.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {d && !d.table_available && (
        <div className="admin-alert warning">
          <span>Extension 03 table (`app.grievance_department_tasks`, Migration 014) is not yet available in this database.</span>
        </div>
      )}

      {d && (
        <section className="admin-kpi-grid">
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Total Tasks</span><span className="admin-kpi-icon navy"><GitBranch size={16} /></span></div>
            <div className="admin-kpi-value">{d.total_items}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Blocked / Escalated</span><span className="admin-kpi-icon amber"><GitBranch size={16} /></span></div>
            <div className="admin-kpi-value">{d.blocked_count}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Loop-Locked Transfers</span><span className="admin-kpi-icon red"><Lock size={16} /></span></div>
            <div className="admin-kpi-value">{d.loop_locked_count}</div>
          </div>
        </section>
      )}

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading interdepartmental tasks...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No interdepartmental tasks recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Task Key</th>
                  <th>Grievance</th>
                  <th>Title (Redacted)</th>
                  <th>Dept</th>
                  <th>Status</th>
                  <th>Loop Lock</th>
                  <th>Deadline</th>
                  <th>Progress</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((t) => (
                  <tr key={t.task_id}>
                    <td className="admin-mono">{t.task_key}</td>
                    <td><Link className="admin-mono" to={`/admin/grievances/${t.grievance_id}`}>{t.tracking_number || t.grievance_id.slice(0, 8)}</Link></td>
                    <td>{t.title_redacted}</td>
                    <td>{t.department_id}</td>
                    <td><span className={`admin-badge ${statusBadgeTone(t.status)}`}>{humanizeEnum(t.status)}</span></td>
                    <td>{t.transfers_locked ? <span className="admin-badge red"><Lock size={11} /> Locked</span> : <span className="admin-badge green">Open</span>}</td>
                    <td>{formatAdminDate(t.deadline_at)}</td>
                    <td>{t.progress_count} updates</td>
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
