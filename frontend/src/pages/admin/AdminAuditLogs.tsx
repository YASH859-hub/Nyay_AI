import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminAuditLogs() {
  const [page, setPage] = useState(1);
  const [entityType, setEntityType] = useState("");
  const query = useQuery({
    queryKey: ["admin", "audit-logs", page, entityType],
    queryFn: () =>
      adminApi.listAuditLogs({
        page,
        page_size: 25,
        target_entity_type: entityType || undefined,
      }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">APPEND-ONLY GOVERNANCE TRAIL</div>
          <h1>Audit Logs</h1>
          <p>Immutable record of administrative role changes, assignments, reassignments, and account status updates.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {d && !d.audit_table_available && (
        <div className="admin-alert warning">
          <span>`app.admin_audit_events` (Migration 019) is not yet applied to this database.</span>
        </div>
      )}

      <section className="admin-card">
        <div className="admin-toolbar">
          <select className="admin-select" value={entityType} onChange={(e) => { setEntityType(e.target.value); setPage(1); }}>
            <option value="">All entity types</option>
            <option value="DEPARTMENT_MEMBERSHIP">Department Membership</option>
            <option value="PROFILE">Profile</option>
            <option value="GRIEVANCE">Grievance</option>
            <option value="POLICY_SNAPSHOT">Policy Snapshot</option>
          </select>
        </div>

        {query.isLoading ? (
          <div className="admin-loading">Loading audit trail...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No administrative audit events recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Timestamp</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Target</th>
                  <th>Outcome</th>
                  <th>Reason</th>
                  <th>Changes</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((log) => (
                  <tr key={log.id}>
                    <td>{formatAdminDateTime(log.occurred_at)}</td>
                    <td><strong>{log.actor_display_name || "Admin"}</strong></td>
                    <td className="admin-mono">{log.action}</td>
                    <td>{humanizeEnum(log.target_entity_type)}<span className="admin-subtext admin-mono">{log.target_entity_id.slice(0, 12)}</span></td>
                    <td><span className={`admin-badge ${statusBadgeTone(log.outcome)}`}>{log.outcome}</span></td>
                    <td>{log.reason}</td>
                    <td style={{ fontSize: 11, maxWidth: 260, overflowWrap: "anywhere" }}>
                      <code>{JSON.stringify(log.new_state)}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {d && d.total_pages > 1 && (
          <div className="admin-pagination">
            <span>Page {d.page} of {d.total_pages} ({d.total_items} events)</span>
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
