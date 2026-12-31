import { useCallback, useEffect, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft, ShieldCheck, Clock3, CalendarDays, MapPin,
  Building2, UserRound, FileText, Paperclip, RefreshCw,
  AlertCircle, LockKeyhole, History, ExternalLink,
  BriefcaseBusiness, CircleCheck, AlertTriangle, Sparkles
} from "lucide-react";
import {
  staffApi,
  type EvidenceAssessmentResponse,
  type StaffAICopilotResponse,
  type StaffGrievanceDetail,
  type StaffGrievanceWorkflowHistoryResponse,
  type AttachmentResponse
} from "../../api/staff";
import "./grievance-details.css";

function dateLabel(value?: string | null) {
  if (!value) return "Not available";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Not available";
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit"
  }).format(date);
}

function remainingLabel(seconds: number) {
  if (seconds <= 0) return "Overdue";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h remaining`;
  if (hours > 0) return `${hours}h ${minutes}m remaining`;
  return `${minutes}m remaining`;
}

function statusLabel(status: string) {
  return status.replaceAll("_", " ");
}

export default function GrievanceDetails() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();

  const [grievance, setGrievance] = useState<StaffGrievanceDetail | null>(null);
  const [workflow, setWorkflow] = useState<StaffGrievanceWorkflowHistoryResponse | null>(null);
  const [attachments, setAttachments] = useState<AttachmentResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [evidenceLoading, setEvidenceLoading] = useState<string | null>(null);
  const [previewEvidence, setPreviewEvidence] = useState<{
    title: string;
    url: string;
    mimeType: string;
  } | null>(null);
  const [assessmentLoading, setAssessmentLoading] = useState(false);
  const [assessment, setAssessment] = useState<EvidenceAssessmentResponse | null>(null);
  const [assessmentError, setAssessmentError] = useState("");
  const [aiLoading, setAiLoading] = useState(false);
  const [aiProposal, setAiProposal] = useState<StaffAICopilotResponse | null>(null);
  const [aiError, setAiError] = useState("");

  const runAiCopilot = async () => {
    if (!id || !grievance || grievance.is_sensitive || grievance.identity_hiding) return;
    setAiLoading(true);
    setAiError("");
    try {
      const response = await staffApi.analyzeCopilot(id, "FULL_LIFECYCLE");
      setAiProposal(response.data);
    } catch {
      setAiError("AI resolution proposal is currently unavailable.");
    } finally {
      setAiLoading(false);
    }
  };

  const loadDetails = useCallback(async (background = false) => {
    if (!id) {
      setError("Grievance reference is missing.");
      setLoading(false);
      return;
    }

    if (background) setRefreshing(true);
    else setLoading(true);

    setError("");

    try {
      const response = await staffApi.getStaffGrievance(id);
      const detail = response.data;
      setGrievance(detail);

      const [historyResult, attachmentResult] = await Promise.allSettled([
        staffApi.getWorkflowHistory(id),
        detail.is_sensitive || detail.identity_hiding
          ? Promise.resolve(null)
          : staffApi.listAttachments(id, { page: 1, page_size: 50 })
      ]);

      if (historyResult.status === "fulfilled") {
        setWorkflow(historyResult.value.data);
      } else {
        setWorkflow(null);
      }

      if (attachmentResult.status === "fulfilled" && attachmentResult.value) {
        setAttachments(attachmentResult.value.data.items);
      } else {
        setAttachments([]);
      }
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (status === 403) {
        setError("You are not authorised to access this grievance.");
      } else if (status === 404) {
        setError("This grievance could not be found.");
      } else {
        setError("Unable to load grievance details. Please try again.");
      }
      setGrievance(null);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [id]);

  useEffect(() => {
    void Promise.resolve().then(() => loadDetails());
  }, [loadDetails]);

  const openEvidence = async (attachment: AttachmentResponse) => {
    if (!id || !attachment.access_allowed || attachment.restricted_by_privacy) return;

    setEvidenceLoading(attachment.attachment_id);
    setError("");
    try {
      const response = await staffApi.getEvidenceAccess(attachment.attachment_id, "full");
      setPreviewEvidence({
        title: attachment.caption || `Evidence · ${attachment.evidence_type.replaceAll("_", " ")}`,
        url: response.data.access_url,
        mimeType: attachment.mime_type,
      });
    } catch {
      setError("Evidence access is unavailable or has expired. Refresh and try again.");
    } finally {
      setEvidenceLoading(null);
    }
  };

  const runEvidenceAssessment = async () => {
    if (!id || !grievance || grievance.is_sensitive || grievance.identity_hiding) return;
    setAssessmentLoading(true);
    setAssessmentError("");
    try {
      const response = await staffApi.getEvidenceAssessment(id);
      setAssessment(response.data);
    } catch {
      setAssessmentError("Unable to run E04 before/after evidence assessment right now.");
    } finally {
      setAssessmentLoading(false);
    }
  };

  const goBackToRecords = () => {
    if (location.key !== "default") {
      navigate(-1);
      return;
    }
    navigate("/officer/queue");
  };

  if (loading) {
    return (
      <main className="gd-state">
        <RefreshCw className="gd-spin" size={25} />
        <span>Loading grievance record...</span>
      </main>
    );
  }

  if (error && !grievance) {
    return (
      <main className="gd-state">
        <div className="gd-state-icon"><AlertCircle size={25} /></div>
        <h2>Grievance unavailable</h2>
        <p>{error}</p>
        <button className="gd-primary-button" onClick={goBackToRecords}>
          <ArrowLeft size={16} /> Go back
        </button>
      </main>
    );
  }

  if (!grievance) return null;

  const sensitive = grievance.is_sensitive || grievance.identity_hiding;
  const overdue = grievance.is_overdue || grievance.remaining_seconds <= 0;

  return (
    <main className="gd-page">
      <header className="gd-topbar">
        <button className="gd-back-button" onClick={goBackToRecords}>
          <ArrowLeft size={16} /> Back to records
        </button>
        <div className="gd-secure-label">
          <ShieldCheck size={15} /> AUTHORISED OFFICER WORKSPACE
        </div>
        <button
          className="gd-refresh-button"
          onClick={() => void loadDetails(true)}
          disabled={refreshing}
          title="Refresh grievance"
        >
          <RefreshCw size={15} className={refreshing ? "gd-spin" : ""} />
          Refresh
        </button>
        {id && (
          <button
            className="gd-refresh-button"
            onClick={() => navigate(`/officer/grievances/${id}/update`)}
          >
            <BriefcaseBusiness size={15} />
            Update grievance
          </button>
        )}
      </header>

      {error && <div className="gd-inline-error"><AlertCircle size={15} />{error}</div>}

      <section className="gd-hero">
        <div className="gd-hero-copy">
          <div className="gd-eyebrow"><span /> GRIEVANCE RECORD / CASE DETAILS</div>
          <div className="gd-title-row">
            <h1>{grievance.title || "Grievance details"}</h1>
            <span className={`gd-status gd-status-${grievance.status.toLowerCase()}`}>
              {statusLabel(grievance.status)}
            </span>
          </div>
          <div className="gd-reference">
            <span>TRACKING NUMBER</span>
            <strong>{grievance.tracking_number}</strong>
          </div>
          <div className="gd-hero-meta">
            <span><CalendarDays size={14} /> Submitted {dateLabel(grievance.submitted_at)}</span>
            <span><Building2 size={14} /> {grievance.department_name}</span>
            <span><MapPin size={14} /> {grievance.taluka_name}</span>
          </div>
        </div>
        <div className="gd-hero-mark"><ShieldCheck size={30} /></div>
      </section>

      <section className="gd-metrics">
        <article className="gd-metric">
          <div className="gd-metric-icon gd-icon-blue"><FileText size={19} /></div>
          <div><span>CASE STATUS</span><strong>{statusLabel(grievance.status)}</strong></div>
        </article>
        <article className="gd-metric">
          <div className="gd-metric-icon gd-icon-amber"><AlertTriangle size={19} /></div>
          <div><span>PRIORITY</span><strong className={`gd-priority-${grievance.priority.toLowerCase()}`}>{grievance.priority}</strong></div>
        </article>
        <article className="gd-metric">
          <div className={`gd-metric-icon ${overdue ? "gd-icon-red" : "gd-icon-teal"}`}><Clock3 size={19} /></div>
          <div><span>SERVICE DEADLINE</span><strong>{remainingLabel(grievance.remaining_seconds)}</strong></div>
        </article>
        <article className="gd-metric">
          <div className="gd-metric-icon gd-icon-purple"><History size={19} /></div>
          <div><span>RECORD VERSION</span><strong>Version {grievance.version}</strong></div>
        </article>
      </section>

      <div className="gd-layout">
        <div className="gd-main-column">
          <section className="gd-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><FileText size={18} /></div>
              <div><span>CASE INFORMATION</span><h2>Grievance description</h2></div>
            </div>

            {sensitive ? (
              <div className="gd-privacy-notice">
                <LockKeyhole size={20} />
                <div>
                  <strong>Protected grievance information</strong>
                  <p>This grievance has additional privacy restrictions. Description, location and evidence are withheld according to access policy.</p>
                </div>
              </div>
            ) : (
              <>
                <div className="gd-description">
                  {grievance.description || "No description is available for this grievance."}
                </div>
                {grievance.location_description && (
                  <div className="gd-location">
                    <MapPin size={16} />
                    <div><span>REPORTED LOCATION</span><p>{grievance.location_description}</p></div>
                  </div>
                )}
              </>
            )}

            <div className="gd-information-grid">
              <div><span>CATEGORY</span><strong>{grievance.category}</strong></div>
              <div><span>SUBCATEGORY</span><strong>{grievance.subcategory}</strong></div>
              <div><span>SUBMISSION LANGUAGE</span><strong>{grievance.original_language.toUpperCase()}</strong></div>
              <div><span>SUBMISSION CHANNEL</span><strong>{grievance.submission_channel}</strong></div>
            </div>
          </section>

          {!sensitive && (
            <section className="gd-card">
              <div className="gd-card-heading">
                <div className="gd-heading-icon"><Sparkles size={18} /></div>
                <div><span>AI COPILOT (A01–A06)</span><h2>Multi-agent analysis &amp; resolution proposal</h2></div>
                <button
                  className="gd-refresh-button"
                  onClick={() => void runAiCopilot()}
                  disabled={aiLoading}
                  style={{ marginLeft: "auto" }}
                >
                  <Sparkles size={15} className={aiLoading ? "gd-spin" : ""} />
                  {aiLoading ? "Analyzing..." : aiProposal ? "Refresh Analysis" : "Run 6-Agent AI Analysis"}
                </button>
              </div>
              {aiError && <div className="gd-no-data">{aiError}</div>}
              {!aiProposal && !aiError && (
                <div className="gd-no-data">
                  Click &ldquo;Run 6-Agent AI Analysis&rdquo; to generate A05 SLA prediction and grounded step-by-step A06 resolution actions.
                </div>
              )}
              {aiProposal?.a06 && (
                <div className="gd-description" style={{ background: "#f0f7ff", border: "1px solid #bfdbfe" }}>
                  {aiProposal.a05 && (
                    <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginBottom: 10, fontSize: "0.84rem", color: "#1e3a8a" }}>
                      <span><strong>Predicted time:</strong> {aiProposal.a05.median_resolution_days != null ? `~${aiProposal.a05.median_resolution_days.toFixed(1)} day(s)` : "Within SLA"}</span>
                      <span><strong>SLA risk:</strong> {aiProposal.a05.risk_level || "STANDARD"}</span>
                      <span><strong>Queue lane:</strong> {(aiProposal.a05.recommended_queue_lane || "STANDARD").replaceAll("_", " ")}</span>
                      {aiProposal.a04?.member_grievance_refs && aiProposal.a04.member_grievance_refs.length > 0 && (
                        <span><strong>Related active:</strong> {aiProposal.a04.member_grievance_refs.length}</span>
                      )}
                    </div>
                  )}
                  <p style={{ margin: "0 0 10px" }}>
                    {aiProposal.a06.problem_assessment || aiProposal.a06.proposed_action_redacted}
                  </p>
                  {aiProposal.a06.resolution_steps && aiProposal.a06.resolution_steps.length > 0 && (
                    <ol style={{ margin: "0 0 10px", paddingLeft: 20, display: "flex", flexDirection: "column", gap: 6 }}>
                      {aiProposal.a06.resolution_steps.map((step) => (
                        <li key={step.step_number} style={{ fontSize: "0.88rem", lineHeight: 1.45 }}>
                          <strong>{step.title}</strong> ({step.responsible_party}): {step.detail}
                        </li>
                      ))}
                    </ol>
                  )}
                  {aiProposal.a06.preventive_measures && aiProposal.a06.preventive_measures.length > 0 && (
                    <p style={{ margin: "0 0 8px", fontSize: "0.84rem", color: "#334155" }}>
                      <strong>Preventive measures:</strong> {aiProposal.a06.preventive_measures.join(" · ")}
                    </p>
                  )}
                  <small style={{ color: "#475569" }}>
                    Mode: {aiProposal.a06.synthesis_mode === "LLM_GROUNDED" ? "Gemini-grounded" : "Policy-grounded"} · Status: {aiProposal.a06.proposal_status.replaceAll("_", " ")} · Officer verification &amp; citizen confirmation required.
                  </small>
                </div>
              )}
            </section>
          )}

          <section className="gd-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><Paperclip size={18} /></div>
              <div><span>SUPPORTING DOCUMENTS</span><h2>Evidence & attachments</h2></div>
              <span className="gd-heading-count">{attachments.length}</span>
            </div>

            {sensitive ? (
              <div className="gd-restricted"><LockKeyhole size={17} /> Evidence access is restricted for this grievance.</div>
            ) : attachments.length === 0 ? (
              <div className="gd-no-data">No attachments are currently available.</div>
            ) : (
              <div className="gd-attachment-list">
                {attachments.map((attachment) => (
                  <div className="gd-attachment" key={attachment.attachment_id}>
                    <div className="gd-file-icon"><FileText size={18} /></div>
                    <div className="gd-file-info">
                      <strong>{attachment.caption || `Evidence · ${attachment.evidence_type.replaceAll("_", " ")}`}</strong>
                      <span>{attachment.mime_type} · {(attachment.file_size_bytes / 1024).toFixed(0)} KB</span>
                    </div>
                    {attachment.access_allowed && !attachment.restricted_by_privacy ? (
                      <button
                        className="gd-file-action"
                        onClick={() => void openEvidence(attachment)}
                        disabled={evidenceLoading === attachment.attachment_id}
                      >
                        {evidenceLoading === attachment.attachment_id ? <RefreshCw size={15} className="gd-spin" /> : <ExternalLink size={15} />}
                        {evidenceLoading === attachment.attachment_id ? "Loading..." : "Preview"}
                      </button>
                    ) : (
                      <span className="gd-restricted-label"><LockKeyhole size={13} /> Restricted</span>
                    )}
                  </div>
                ))}
              </div>
            )}

            {!sensitive && attachments.length > 0 && (
              <div style={{ marginTop: 14, paddingTop: 14, borderTop: "1px solid #e2e8f0" }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                  <div>
                    <strong style={{ fontSize: "0.9rem", color: "#0f172a" }}>E04 Before / After Field Verification</strong>
                    <p style={{ margin: "2px 0 0", fontSize: "0.8rem", color: "#64748b" }}>
                      Advisory comparison for reused photos, timestamp/location uncertainty, and human review.
                    </p>
                  </div>
                  <button
                    type="button"
                    className="gd-file-action"
                    disabled={assessmentLoading}
                    onClick={() => void runEvidenceAssessment()}
                  >
                    {assessmentLoading ? <RefreshCw size={14} className="gd-spin" /> : <ShieldCheck size={14} />}
                    {assessmentLoading ? "Assessing..." : assessment ? "Refresh E04 Check" : "Run E04 Verification"}
                  </button>
                </div>

                {assessmentError && (
                  <p style={{ color: "#b91c1c", fontSize: "0.84rem", marginTop: 8 }}>{assessmentError}</p>
                )}

                {assessment && (
                  <div style={{ marginTop: 10, display: "grid", gap: 10 }}>
                    {assessment.pairs.length === 0 ? (
                      <div className="gd-no-data">
                        No linked before-and-after evidence pair yet. Start work and upload an After-repair photo on Update Grievance to compare.
                      </div>
                    ) : (
                      assessment.pairs.map((pair) => (
                        <div
                          key={`${pair.before_attachment_id}-${pair.after_attachment_id}`}
                          style={{
                            padding: "12px 14px",
                            borderRadius: 10,
                            border: pair.possible_reuse ? "1px solid #fca5a5" : "1px solid #cbd5e1",
                            background: pair.possible_reuse ? "#fef2f2" : "#f8fafc",
                            fontSize: "0.86rem",
                          }}
                        >
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", marginBottom: 6 }}>
                            <strong style={{ color: "#0f172a" }}>Assessment: {pair.assessment.replaceAll("_", " ")}</strong>
                            {pair.possible_reuse && (
                              <span style={{ background: "#dc2626", color: "#fff", padding: "2px 8px", borderRadius: 999, fontSize: "0.75rem", fontWeight: 700 }}>
                                POSSIBLE REUSED PHOTO — HUMAN REVIEW REQUIRED
                              </span>
                            )}
                            <span style={{ background: "#e2e8f0", color: "#334155", padding: "2px 8px", borderRadius: 999, fontSize: "0.75rem" }}>
                              Repair proven by AI: {pair.repair_proven ? "Yes" : "No (human review required)"}
                            </span>
                          </div>
                          <div style={{ color: "#475569", fontSize: "0.82rem", marginBottom: 6 }}>
                            Location: <strong>{pair.location_consistency.replaceAll("_", " ")}</strong> · Timestamp: <strong>{pair.timestamp_consistency.replaceAll("_", " ")}</strong>
                          </div>
                          {pair.observations.length > 0 && (
                            <ul style={{ margin: "4px 0", paddingLeft: 18, color: "#1e293b" }}>
                              {pair.observations.map((obs, idx) => <li key={idx}>{obs}</li>)}
                            </ul>
                          )}
                          {pair.officer_note && (
                            <p style={{ margin: "6px 0 0", color: "#334155", fontStyle: "italic" }}>{pair.officer_note}</p>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>
            )}
          </section>

          {previewEvidence && (
            <div
              role="dialog"
              aria-modal="true"
              aria-label="Evidence image preview"
              onClick={() => setPreviewEvidence(null)}
              style={{
                position: "fixed",
                inset: 0,
                background: "rgba(15, 23, 42, 0.72)",
                display: "grid",
                placeItems: "center",
                zIndex: 1000,
                padding: 20,
              }}
            >
              <div
                onClick={(e) => e.stopPropagation()}
                style={{
                  background: "#ffffff",
                  borderRadius: 14,
                  maxWidth: 860,
                  width: "100%",
                  maxHeight: "90vh",
                  overflow: "auto",
                  padding: 16,
                  boxShadow: "0 24px 60px rgba(0, 0, 0, 0.35)",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 12 }}>
                  <strong style={{ color: "#0f172a" }}>{previewEvidence.title}</strong>
                  <div style={{ display: "flex", gap: 8 }}>
                    <a
                      href={previewEvidence.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="gd-file-action"
                      style={{ textDecoration: "none" }}
                    >
                      <ExternalLink size={14} /> Open in new tab
                    </a>
                    <button type="button" className="gd-file-action" onClick={() => setPreviewEvidence(null)}>
                      Close
                    </button>
                  </div>
                </div>
                <img
                  src={previewEvidence.url}
                  alt={previewEvidence.title}
                  style={{ width: "100%", maxHeight: "72vh", objectFit: "contain", borderRadius: 8, background: "#f1f5f9" }}
                />
              </div>
            </div>
          )}

          <section className="gd-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><History size={18} /></div>
              <div><span>CASE ACTIVITY</span><h2>Workflow history</h2></div>
            </div>

            {!workflow ? (
              <div className="gd-no-data">Workflow history is currently unavailable.</div>
            ) : workflow.audit_trail.length === 0 ? (
              <div className="gd-no-data">No workflow activity has been recorded yet.</div>
            ) : (
              <div className="gd-timeline">
                {workflow.audit_trail.map((entry) => (
                  <article className="gd-timeline-item" key={entry.audit_id}>
                    <div className="gd-timeline-marker"><CircleCheck size={15} /></div>
                    <div className="gd-timeline-content">
                      <div className="gd-timeline-top">
                        <strong>{statusLabel(entry.action_type)}</strong>
                        <time>{dateLabel(entry.occurred_at)}</time>
                      </div>
                      <p>{statusLabel(entry.previous_status)} <span>→</span> {statusLabel(entry.new_status)}</p>
                      <div className="gd-timeline-actor">
                        <UserRound size={13} />
                        {entry.actor_display_name || "Authorised staff member"}
                        <span>{entry.actor_role_snapshot}</span>
                      </div>
                      {entry.internal_reason && <div className="gd-timeline-reason">{entry.internal_reason}</div>}
                    </div>
                  </article>
                ))}
              </div>
            )}
          </section>
        </div>

        <aside className="gd-side-column">
          <section className="gd-card gd-side-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><BriefcaseBusiness size={18} /></div>
              <div><span>ASSIGNMENT</span><h2>Case ownership</h2></div>
            </div>
            <div className="gd-side-detail">
              <span>DEPARTMENT</span>
              <strong>{grievance.department_name}</strong>
            </div>
            <div className="gd-side-detail">
              <span>ASSIGNED OFFICER</span>
              <strong>{grievance.active_assignment?.officer_display_name || "Not currently assigned"}</strong>
            </div>
            <div className="gd-side-detail">
              <span>ASSIGNED ON</span>
              <strong>{dateLabel(grievance.active_assignment?.assigned_at)}</strong>
            </div>
            <div className="gd-side-detail">
              <span>ASSIGNMENT STATUS</span>
              <strong>{grievance.active_assignment?.is_active ? "Active" : "No active assignment"}</strong>
            </div>
          </section>

          <section className="gd-card gd-side-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><Clock3 size={18} /></div>
              <div><span>SERVICE LEVEL</span><h2>SLA monitoring</h2></div>
            </div>
            <div className={`gd-sla-banner ${overdue ? "gd-sla-overdue" : "gd-sla-active"}`}>
              {overdue ? <AlertTriangle size={18} /> : <Clock3 size={18} />}
              <div><strong>{overdue ? "Deadline exceeded" : "SLA countdown active"}</strong><span>{remainingLabel(grievance.remaining_seconds)}</span></div>
            </div>
            <div className="gd-side-detail"><span>SLA ALLOCATION</span><strong>{grievance.sla_days} days</strong></div>
            <div className="gd-side-detail"><span>DUE DATE</span><strong>{dateLabel(grievance.sla_due_at)}</strong></div>
          </section>

          <section className="gd-card gd-side-card">
            <div className="gd-card-heading">
              <div className="gd-heading-icon"><ShieldCheck size={18} /></div>
              <div><span>WORKFLOW CONTROL</span><h2>Available actions</h2></div>
            </div>
            {grievance.workflow_restricted ? (
              <div className="gd-restricted"><LockKeyhole size={16} />{grievance.workflow_restriction_reason || "Workflow actions are restricted."}</div>
            ) : grievance.allowed_actions.length === 0 ? (
              <div className="gd-no-data">No actions are currently available.</div>
            ) : (
              <div className="gd-action-list">
                {grievance.allowed_actions.map((action) => (
                  <div className="gd-action-item" key={action}>
                    <CircleCheck size={15} /><span>{action.replaceAll("_", " ")}</span>
                  </div>
                ))}
              </div>
            )}
            <p className="gd-policy-note">Actions are determined by the authorised backend workflow policy.</p>
          </section>

          {grievance.resolution && (
            <section className="gd-card gd-side-card">
              <div className="gd-card-heading">
                <div className="gd-heading-icon"><CircleCheck size={18} /></div>
                <div><span>RESOLUTION RECORD</span><h2>Latest resolution</h2></div>
              </div>
              <p className="gd-resolution-text">{grievance.resolution.public_resolution_summary}</p>
              <div className="gd-side-detail"><span>RESOLVED BY</span><strong>{grievance.resolution.resolved_by_display_name || "Authorised officer"}</strong></div>
              <div className="gd-side-detail"><span>RESOLVED ON</span><strong>{dateLabel(grievance.resolution.resolved_at)}</strong></div>
            </section>
          )}
        </aside>
      </div>

      <footer className="gd-footer">
        <span>NYAY SAATHI · OFFICER PORTAL</span>
        <span>Confidential grievance record · Version {grievance.version}</span>
      </footer>
    </main>
  );
}
