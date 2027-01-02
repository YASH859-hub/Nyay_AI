import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import axios from "axios";
import {
  ArrowLeft, ShieldCheck, FileText, UploadCloud, CheckCircle2,
  AlertCircle, RefreshCw, LockKeyhole, ClipboardCheck, Sparkles
} from "lucide-react";
import { staffApi, type StaffAICopilotResponse, type StaffGrievanceDetail } from "../../api/staff";
import "./update-grievance.css";

function extractErrorMessage(e: unknown, fallback: string): string {
  if (axios.isAxiosError(e)) {
    const data = e.response?.data as
      | { error?: { message?: string; code?: string }; detail?: string }
      | undefined;
    if (data?.error?.message) return data.error.message;
    if (typeof data?.detail === "string" && data.detail.trim()) return data.detail;
  }
  if (e instanceof Error && e.message) return e.message;
  return fallback;
}

export default function UpdateGrievance() {
  const { id = "" } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [record, setRecord] = useState<StaffGrievanceDetail | null>(null);
  const [summary, setSummary] = useState("");
  const [notes, setNotes] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [uploadedAttachmentIds, setUploadedAttachmentIds] = useState<string[]>([]);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiProposal, setAiProposal] = useState<StaffAICopilotResponse | null>(null);
  const [aiError, setAiError] = useState("");

  async function generateAiProposal() {
    if (!id || !record || record.is_sensitive || record.identity_hiding) return;
    setAiLoading(true);
    setAiError("");
    try {
      const response = await staffApi.analyzeCopilot(id, "FULL_LIFECYCLE");
      setAiProposal(response.data);
    } catch {
      setAiError("AI resolution proposal is currently unavailable. You can still enter the resolution manually.");
    } finally {
      setAiLoading(false);
    }
  }

  const load = useCallback(async (background = false) => {
    if (!id) return;
    if (!background) {
      setLoading(true);
      setError("");
    }
    try {
      const response = await staffApi.getStaffGrievance(id);
      setRecord(response.data);
    } catch {
      if (!background) {
        setError("Unable to load grievance. Check your access and try again.");
      }
    } finally {
      if (!background) setLoading(false);
    }
  }, [id]);

  useEffect(() => { void Promise.resolve().then(() => load(false)); }, [load]);

  async function startWork() {
    if (!record?.allowed_actions.includes("START_WORK")) return;
    if (!window.confirm("Start work on this grievance?")) return;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      await staffApi.startWork(id, { expected_version: record.version }, crypto.randomUUID());
      setSuccess("Work started successfully. Status is now IN PROGRESS — After-repair photo upload is unlocked.");
      await load(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(extractErrorMessage(e, "Unable to start work."));
      await load(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally { setBusy(false); }
  }

  async function uploadEvidence() {
    if (!record || !files.length || record.is_sensitive || record.identity_hiding) return;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const added: string[] = [];
      for (const file of files) {
        const form = new FormData();
        form.append("file", file);
        const response = await staffApi.uploadResolutionEvidence(
          id, form, record.version, crypto.randomUUID(), file.name
        );
        added.push(response.data.attachment_id);
      }
      setUploadedAttachmentIds((current) => [...current, ...added]);
      setFiles([]);
      setSuccess(`Uploaded ${added.length} After-repair photo(s) successfully.`);
      await load(true);
    } catch (e) {
      setError(extractErrorMessage(e, "Evidence upload failed."));
      await load(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally { setBusy(false); }
  }

  async function resolveGrievance() {
    if (!record?.allowed_actions.includes("RESOLVE")) return;
    if (summary.trim().length < 20) {
      setError("Resolution summary must contain at least 20 characters.");
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    if (!window.confirm("Confirm grievance resolution?")) return;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const attachmentIds = [...uploadedAttachmentIds];
      // Auto-upload any newly selected After-repair photos so officers never accidentally
      // resolve without attaching their selected evidence.
      if (files.length > 0 && !record.is_sensitive && !record.identity_hiding) {
        for (const file of files) {
          const form = new FormData();
          form.append("file", file);
          const upRes = await staffApi.uploadResolutionEvidence(
            id, form, record.version, crypto.randomUUID(), file.name
          );
          attachmentIds.push(upRes.data.attachment_id);
        }
        setUploadedAttachmentIds(attachmentIds);
        setFiles([]);
      }
      await staffApi.resolve(id, {
        expected_version: record.version,
        public_resolution_summary: summary.trim(),
        internal_resolution_notes: notes.trim() || null,
        resolution_attachment_ids: attachmentIds
      }, crypto.randomUUID());
      setSuccess("Resolution submitted successfully! Status is now RESOLVED and sent to the citizen for confirmation.");
      await load(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(extractErrorMessage(e, "Resolution submission failed."));
      await load(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally { setBusy(false); }
  }

  if (loading) return <main className="ug-state"><RefreshCw className="ug-spin" /> Loading grievance...</main>;
  if (!record) return <main className="ug-state"><AlertCircle /><p>{error}</p><button onClick={() => navigate(-1)}>Go back</button></main>;

  const restricted = record.is_sensitive || record.identity_hiding;
  const canResolve = record.allowed_actions.includes("RESOLVE");
  const canStart = record.allowed_actions.includes("START_WORK");

  return (
    <main className="ug-page">
      <header className="ug-top">
        <button className="ug-back" onClick={() => navigate(`/officer/grievances/${id}`)}><ArrowLeft size={17} /> Back to grievance</button>
        <span className="ug-secure"><ShieldCheck size={16} /> AUTHORISED OFFICER WORKSPACE</span>
      </header>

      <section className="ug-heading">
        <div><span className="ug-eyebrow">CASE MANAGEMENT / WORKFLOW</span><h1>Update Grievance</h1><p>Manage work progress and record the resolution.</p></div>
        <div className="ug-reference"><span>TRACKING NUMBER</span><strong>{record.tracking_number}</strong><small>Version {record.version}</small></div>
      </section>

      {error && <div className="ug-alert error"><AlertCircle size={17} />{error}</div>}
      {success && <div className="ug-alert success"><CheckCircle2 size={17} />{success}</div>}

      {restricted && <div className="ug-privacy"><LockKeyhole size={18} />This grievance has additional privacy restrictions. Evidence upload is disabled.</div>}

      <div className="ug-layout">
        <section className="ug-main">
          <article className="ug-card">
            <div className="ug-card-title"><div className="ug-icon"><ClipboardCheck size={19} /></div><div><span>WORKFLOW ACTION</span><h2>Case progress</h2></div></div>
            <div className="ug-status-row"><div><span>Current status</span><strong>{record.status.replaceAll("_", " ")}</strong></div><div><span>Priority</span><strong>{record.priority}</strong></div></div>
            {canStart && <button className="ug-primary" disabled={busy} onClick={() => void startWork()}><CheckCircle2 size={17} /> Start Work</button>}
            {!canStart && <p className="ug-help">Start Work action is not currently available.</p>}
          </article>

          <article className="ug-card">
            <div className="ug-card-title"><div className="ug-icon"><FileText size={19} /></div><div><span>RESOLUTION RECORD</span><h2>Resolution details</h2></div></div>
            {!restricted && (
              <div style={{ marginBottom: 16, padding: "12px 14px", borderRadius: 10, background: "#f0f7ff", border: "1px solid #bfdbfe" }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <Sparkles size={16} color="#1d4ed8" />
                    <strong style={{ fontSize: "0.92rem", color: "#1e3a8a" }}>AI Suggested Resolution (A06 Copilot)</strong>
                  </div>
                  <button
                    type="button"
                    className="ug-secondary"
                    disabled={aiLoading || busy}
                    onClick={() => void generateAiProposal()}
                  >
                    {aiLoading ? <RefreshCw size={15} className="ug-spin" /> : <Sparkles size={15} />}
                    {aiLoading ? "Analyzing..." : aiProposal ? "Refresh AI Proposal" : "Generate AI Proposal"}
                  </button>
                </div>
                {aiError && <p className="ug-help" style={{ color: "#b91c1c", marginTop: 8 }}>{aiError}</p>}
                {aiProposal?.a06 && (
                  <div style={{ marginTop: 10 }}>
                    {aiProposal.a05 && (
                      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 8, fontSize: "0.82rem", color: "#1e3a8a" }}>
                        <span><strong>Predicted:</strong> {aiProposal.a05.median_resolution_days != null ? `~${aiProposal.a05.median_resolution_days.toFixed(1)}d` : "Within SLA"}</span>
                        <span><strong>Risk:</strong> {aiProposal.a05.risk_level || "STANDARD"}</span>
                        <span><strong>Lane:</strong> {(aiProposal.a05.recommended_queue_lane || "STANDARD").replaceAll("_", " ")}</span>
                      </div>
                    )}
                    <p style={{ margin: "0 0 8px", fontSize: "0.9rem", color: "#1e293b", lineHeight: 1.5 }}>
                      {aiProposal.a06.problem_assessment || aiProposal.a06.proposed_action_redacted}
                    </p>
                    {aiProposal.a06.resolution_steps && aiProposal.a06.resolution_steps.length > 0 && (
                      <ol style={{ margin: "0 0 8px", paddingLeft: 18, fontSize: "0.85rem", color: "#334155", lineHeight: 1.45 }}>
                        {aiProposal.a06.resolution_steps.map((step) => (
                          <li key={step.step_number}>
                            <strong>{step.title}</strong> ({step.responsible_party}): {step.detail}
                          </li>
                        ))}
                      </ol>
                    )}
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                      <small style={{ color: "#475569" }}>
                        Advisory proposal only — officer verification and citizen confirmation required.
                      </small>
                      <button
                        type="button"
                        className="ug-secondary"
                        onClick={() => {
                          const steps = aiProposal.a06?.resolution_steps || [];
                          const formatted = steps.length > 0
                            ? steps.map((s) => `${s.step_number}. ${s.title}: ${s.detail}`).join("\n")
                            : (aiProposal.a06?.proposed_action_redacted || "");
                          setSummary(formatted.slice(0, 2000));
                        }}
                      >
                        Use as Resolution Summary
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
            <label className="ug-label" htmlFor="ug-summary">Public resolution summary *</label>
            <p className="ug-help">This summary becomes part of the citizen-facing resolution record. Minimum 20 characters.</p>
            <textarea id="ug-summary" value={summary} onChange={e => setSummary(e.target.value)} maxLength={2000} placeholder="Describe the action taken and outcome..." />
            <div className="ug-counter">{summary.length}/2000</div>
            <label className="ug-label" htmlFor="ug-notes">Internal officer notes</label>
            <p className="ug-help">Internal notes are not included in the public summary.</p>
            <textarea id="ug-notes" value={notes} onChange={e => setNotes(e.target.value)} maxLength={2000} placeholder="Internal observations or administrative notes..." />
            <div className="ug-counter">{notes.length}/2000</div>
          </article>

          <article className="ug-card">
            <div className="ug-card-title"><div className="ug-icon"><UploadCloud size={19} /></div><div><span>SUPPORTING DOCUMENTATION</span><h2>Resolution evidence (After-repair photo)</h2></div></div>
            {restricted ? (
              <div className="ug-privacy"><LockKeyhole size={17} />Evidence upload is disabled for sensitive or identity-protected grievances.</div>
            ) : record.status !== "IN_PROGRESS" ? (
              <div className="ug-privacy">
                <LockKeyhole size={17} />
                {canStart
                  ? 'Click "Start Work" above first to move this grievance to IN PROGRESS and unlock After-repair photo upload.'
                  : "After-repair evidence upload is available while the grievance is IN PROGRESS."}
              </div>
            ) : <>
              <label className="ug-drop"><UploadCloud size={25} /><strong>Select After-repair photo(s)</strong><span>JPEG, PNG, or WEBP (max 5 MiB) — auto-uploaded on Submit Resolution or via Upload button below</span><input type="file" accept="image/jpeg,image/png,image/webp" multiple onChange={e => setFiles(Array.from(e.target.files || []))} /></label>
              {files.map((file, index) => <p className="ug-file" key={`${file.name}-${index}`}>{file.name}</p>)}
              {uploadedAttachmentIds.length > 0 && (
                <p className="ug-help" style={{ color: "#15803d", fontWeight: 600 }}>
                  {uploadedAttachmentIds.length} resolution photo(s) uploaded and ready to link.
                </p>
              )}
              <button className="ug-secondary" disabled={busy || !files.length} onClick={() => void uploadEvidence()}><UploadCloud size={17} /> Upload evidence</button>
            </>}
          </article>
        </section>

        <aside className="ug-side">
          <article className="ug-card ug-summary-card">
            <span className="ug-eyebrow">SUBMISSION CHECK</span><h2>Resolution readiness</h2>
            <div className="ug-check"><CheckCircle2 size={17} /><span>Workflow permission</span><strong>{canResolve ? "Available" : "Unavailable"}</strong></div>
            <div className="ug-check"><CheckCircle2 size={17} /><span>Public summary</span><strong>{summary.trim().length >= 20 ? "Ready" : "Required"}</strong></div>
            <div className="ug-check"><CheckCircle2 size={17} /><span>Privacy policy</span><strong>{restricted ? "Restricted" : "Applied"}</strong></div>
            <button className="ug-primary ug-resolve" disabled={busy || !canResolve || restricted || summary.trim().length < 20} onClick={() => void resolveGrievance()}><CheckCircle2 size={17} /> Submit Resolution</button>
            <p className="ug-footnote">All submissions are subject to backend authorisation and workflow validation.</p>
          </article>
        </aside>
      </div>
    </main>
  );
}
