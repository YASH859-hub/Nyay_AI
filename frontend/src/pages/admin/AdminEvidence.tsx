import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminEvidence() {
  const [page, setPage] = useState(1);
  const query = useQuery({
    queryKey: ["admin", "evidence", page],
    queryFn: () => adminApi.listEvidence({ page, page_size: 25 }),
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E04 &bull; FIELD VERIFICATION</div>
          <h1>Evidence Review</h1>
          <p>Authorized evidence metadata (no raw storage keys exposed). AI assessment is advisory and never constitutes proof of completion.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {d && !d.table_available && (
        <div className="admin-alert warning">
          <span>Evidence table (`app.grievance_attachments`, Migration 011) is not yet available in this database.</span>
        </div>
      )}

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading field evidence metadata...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No evidence attachments recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Grievance</th>
                  <th>Type</th>
                  <th>Upload Status</th>
                  <th>Format / Size</th>
                  <th>Dimensions</th>
                  <th>Caption (Redacted)</th>
                  <th>Review</th>
                  <th>Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((ev) => (
                  <tr key={ev.attachment_id}>
                    <td><Link className="admin-mono" to={`/admin/grievances/${ev.grievance_id}`}>{ev.tracking_number || ev.grievance_id.slice(0, 8)}</Link></td>
                    <td>{humanizeEnum(ev.evidence_type)}</td>
                    <td><span className={`admin-badge ${statusBadgeTone(ev.upload_status)}`}>{ev.upload_status}</span></td>
                    <td>{ev.mime_type} &bull; {(ev.file_size_bytes / 1024).toFixed(0)} KB</td>
                    <td>{ev.width} &times; {ev.height}</td>
                    <td>{ev.caption_redacted || "—"}</td>
                    <td><span className="admin-badge amber">Human Verification Req.</span></td>
                    <td>{formatAdminDateTime(ev.created_at)}</td>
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
