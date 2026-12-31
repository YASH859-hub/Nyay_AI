import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminNotifications() {
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "notifications", page],
    queryFn: () => adminApi.listNotifications({ page, page_size: 25 }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">OUTBOX &amp; DELIVERY MONITORING</div>
          <h1>Notifications</h1>
          <p>Transactional notification outbox intents and per-channel delivery states (alias-masked; no real contacts exposed).</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading notification outbox...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No notification events in the outbox yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Event Type</th>
                  <th>Recipient Alias</th>
                  <th>Template</th>
                  <th>Language</th>
                  <th>Channels</th>
                  <th>Sensitive Masked</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((n) => (
                  <tr key={n.outbox_id}>
                    <td><strong>{humanizeEnum(n.event_type)}</strong></td>
                    <td className="admin-mono">{n.recipient_alias}</td>
                    <td>{n.template}</td>
                    <td>{n.preferred_language.toUpperCase()}</td>
                    <td>
                      {Object.keys(n.delivery_statuses).length === 0 ? (
                        <span className="admin-badge slate">Queued</span>
                      ) : (
                        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                          {Object.entries(n.delivery_statuses).map(([ch, st]) => (
                            <span key={ch} className={`admin-badge ${statusBadgeTone(st)}`}>
                              {ch}: {st}
                            </span>
                          ))}
                        </div>
                      )}
                    </td>
                    <td>{n.is_sensitive_masked ? "Yes" : "No"}</td>
                    <td>{formatAdminDateTime(n.created_at)}</td>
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
