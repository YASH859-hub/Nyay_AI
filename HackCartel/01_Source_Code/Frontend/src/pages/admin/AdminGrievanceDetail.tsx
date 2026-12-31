import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ShieldAlert } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import {
  formatAdminDateTime,
  humanizeEnum,
  priorityBadgeTone,
  statusBadgeTone,
} from "./adminUi";
import "./admin-pages.css";

export default function AdminGrievanceDetail() {
  const { grievanceId = "" } = useParams();
  const detailQuery = useQuery({
    queryKey: ["admin", "grievances", grievanceId],
    queryFn: () => adminApi.getGrievanceDetail(grievanceId),
    enabled: Boolean(grievanceId),
  });

  if (detailQuery.isLoading) {
    return <div className="admin-card"><div className="admin-loading">Loading grievance timeline...</div></div>;
  }
  if (detailQuery.isError || !detailQuery.data) {
    return (
      <div className="admin-page">
        <div className="admin-alert error">
          <span>{extractAdminApiError(detailQuery.error).message}</span>
        </div>
        <Link to="/admin/grievances" className="admin-btn" style={{ alignSelf: "flex-start" }}>
          <ArrowLeft size={14} /> Back to All Grievances
        </Link>
      </div>
    );
  }

  const d = detailQuery.data;
  const g = d.grievance;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">GRIEVANCE DOSSIER &bull; {g.tracking_number}</div>
          <h1>{g.title}</h1>
          <p>
            Filed {formatAdminDateTime(g.submitted_at)} &bull; {g.taluka_name} &bull; Language: {d.original_language.toUpperCase()}
          </p>
        </div>
        <div className="admin-header-actions">
          <Link to="/admin/assignments" className="admin-btn teal">Assign / Reassign</Link>
          <Link to="/admin/grievances" className="admin-btn"><ArrowLeft size={14} /> Back</Link>
        </div>
      </div>

      {(g.is_sensitive || g.identity_hiding) && (
        <div className="admin-alert warning">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
            <ShieldAlert size={16} />
            <strong>Protected Record:</strong> Citizen identity and sensitive details are masked according to category policy. Human review is mandatory.
          </span>
        </div>
      )}

      <div className="admin-two-col">
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <section className="admin-card">
            <div className="admin-card-header"><h2>Overview &amp; Policy</h2></div>
            <div className="admin-card-body">
              <div className="admin-detail-grid">
                <div className="admin-detail-item"><span>Tracking Number</span><strong className="admin-mono">{g.tracking_number}</strong></div>
                <div className="admin-detail-item"><span>Status &amp; Priority</span><strong><span className={`admin-badge ${statusBadgeTone(g.status)}`}>{humanizeEnum(g.status)}</span> <span className={`admin-badge ${priorityBadgeTone(g.priority)}`}>{g.priority}</span></strong></div>
                <div className="admin-detail-item"><span>Category &amp; Department</span><strong>{g.category_name || g.category_id} &bull; {g.department_name || g.department_id}</strong></div>
                <div className="admin-detail-item"><span>Assigned Officer</span><strong>{g.assigned_officer_name || "Unassigned"}</strong></div>
                <div className="admin-detail-item"><span>Original SLA Deadline</span><strong style={{ color: g.is_overdue ? "#b42318" : undefined }}>{formatAdminDateTime(g.sla_due_at)} ({g.sla_days}d)</strong></div>
                <div className="admin-detail-item"><span>Citizen Reference / Policy</span><strong>{g.citizen_display_name} &bull; {g.policy_version || "Current"}</strong></div>
              </div>
              <div style={{ marginTop: 14 }}>
                <span className="admin-subtext" style={{ fontWeight: 700, textTransform: "uppercase" }}>Description (Privacy Redacted)</span>
                <p style={{ margin: "6px 0 0", lineHeight: 1.6, fontSize: 13.5 }}>{d.description_redacted}</p>
              </div>
              {d.location_description_redacted && (
                <div style={{ marginTop: 10 }}>
                  <span className="admin-subtext" style={{ fontWeight: 700, textTransform: "uppercase" }}>Location Description</span>
                  <p style={{ margin: "4px 0 0", fontSize: 13 }}>{d.location_description_redacted}</p>
                </div>
              )}
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h2>Chronological Timeline ({d.events.length})</h2></div>
            <div className="admin-card-body">
              {d.events.length === 0 ? (
                <div className="admin-empty">No timeline events recorded.</div>
              ) : (
                <div className="admin-timeline">
                  {d.events.map((e) => (
                    <div className="admin-timeline-item" key={e.event_id}>
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                        <strong style={{ fontSize: 12.5 }}>{humanizeEnum(e.event_type)} &rarr; {humanizeEnum(e.new_status)}</strong>
                        <span className="admin-subtext">{formatAdminDateTime(e.occurred_at)}</span>
                      </div>
                      <span className="admin-subtext">Actor: {e.actor_type}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h2>Resolutions &amp; Reopenings</h2></div>
            <div className="admin-card-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {d.resolutions.length === 0 && d.reopenings.length === 0 ? (
                <div className="admin-empty">No resolutions or reopenings recorded yet.</div>
              ) : (
                <>
                  {d.resolutions.map((r) => (
                    <div key={r.resolution_id} className="admin-detail-item">
                      <span>Cycle #{r.resolution_cycle} &bull; {formatAdminDateTime(r.resolved_at)} &bull; {r.resolved_within_sla ? "Within SLA" : "Late"}</span>
                      <strong>{r.public_summary}</strong>
                    </div>
                  ))}
                  {d.reopenings.map((rp) => (
                    <div key={rp.reopening_id} className="admin-detail-item" style={{ borderColor: "#fecaca", background: "#fef2f2" }}>
                      <span>Reopening #{rp.reopening_sequence} &bull; {formatAdminDateTime(rp.reopened_at)}</span>
                      <strong>{rp.reason_redacted || "Citizen reopened grievance"}</strong>
                    </div>
                  ))}
                </>
              )}
            </div>
          </section>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <section className="admin-card">
            <div className="admin-card-header"><h3>Assignment History ({d.assignments.length})</h3></div>
            <div className="admin-card-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {d.assignments.length === 0 ? (
                <p className="admin-subtext">No assignments yet.</p>
              ) : d.assignments.map((a) => (
                <div key={a.assignment_id} className="admin-detail-item">
                  <span>{formatAdminDateTime(a.assigned_at)} &bull; {a.is_active ? "Active" : "Ended"} &bull; by {a.assigned_by_role}</span>
                  <strong>{a.officer_name || a.officer_membership_id.slice(0, 8)}</strong>
                  {a.assignment_reason && <div className="admin-subtext">{a.assignment_reason}</div>}
                </div>
              ))}
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h3>Linked Tasks (E03: {d.tasks.length})</h3></div>
            <div className="admin-card-body">
              {d.tasks.length === 0 ? <p className="admin-subtext">No interdepartmental tasks linked.</p> : d.tasks.map((t) => (
                <div key={t.task_id} className="admin-detail-item" style={{ marginBottom: 8 }}>
                  <span>{t.department_id} &bull; {humanizeEnum(t.status)} {t.transfers_locked ? "• LOOP LOCKED" : ""}</span>
                  <strong>{t.title_redacted}</strong>
                </div>
              ))}
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h3>Follow-ups (E05: {d.followups.length})</h3></div>
            <div className="admin-card-body">
              {d.followups.length === 0 ? <p className="admin-subtext">No pending follow-ups.</p> : d.followups.map((f) => (
                <div key={f.followup_id} className="admin-detail-item" style={{ marginBottom: 8 }}>
                  <span>{humanizeEnum(f.followup_type)} &bull; Reminders: {f.reminder_count}/{f.maximum_reminders}</span>
                  <strong>{humanizeEnum(f.status)}</strong>
                </div>
              ))}
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h3>Evidence Metadata (E04: {d.evidence.length})</h3></div>
            <div className="admin-card-body">
              {d.evidence.length === 0 ? <p className="admin-subtext">No evidence files attached.</p> : d.evidence.map((ev) => (
                <div key={ev.attachment_id} className="admin-detail-item" style={{ marginBottom: 8 }}>
                  <span>{humanizeEnum(ev.evidence_type)} &bull; {ev.mime_type}</span>
                  <strong>{ev.caption_redacted || ev.upload_status}</strong>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
