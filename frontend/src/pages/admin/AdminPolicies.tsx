import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, RefreshCw, ShieldCheck, Upload } from "lucide-react";
import {
  adminApi,
  extractAdminApiError,
  type AdminPolicyPreviewResponse,
  type AdminPolicyValidationResponse,
} from "../../api/admin";
import { formatAdminDateTime } from "./adminUi";
import "./admin-pages.css";

export default function AdminPolicies() {
  const queryClient = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [version, setVersion] = useState("");
  const [validation, setValidation] = useState<AdminPolicyValidationResponse | null>(null);
  const [preview, setPreview] = useState<AdminPolicyPreviewResponse | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "error" | "warning"; text: string } | null>(null);

  const historyQuery = useQuery({
    queryKey: ["admin", "policy-history"],
    queryFn: () => adminApi.getPolicyHistory(50),
  });

  const buildForm = () => {
    if (!file || !version.trim()) throw new Error("Select a policy ZIP archive and specify a version.");
    const fd = new FormData();
    fd.append("archive", file);
    fd.append("version", version.trim());
    return fd;
  };

  const validateMutation = useMutation({
    mutationFn: () => adminApi.validatePolicy(buildForm()),
    onSuccess: (res) => {
      setValidation(res);
      setNotice({
        tone: res.valid === false ? "warning" : "success",
        text: res.valid === false ? "Validation reported issues. Review errors below." : "Policy archive validated cleanly.",
      });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const previewMutation = useMutation({
    mutationFn: () => adminApi.previewPolicy(buildForm()),
    onSuccess: (res) => {
      setPreview(res);
      setNotice({ tone: "success", text: "Impact preview generated. Review changes before activating." });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const activateMutation = useMutation({
    mutationFn: () => {
      const fd = buildForm();
      const expectedRev =
        preview?.current_policy_revision ||
        historyQuery.data?.active_policy_revision ||
        historyQuery.data?.items?.[0]?.policy_revision ||
        "";
      const fingerprint =
        preview?.snapshot_fingerprint || validation?.snapshot_fingerprint || "";
      fd.append("expected_policy_revision", expectedRev);
      fd.append("expected_snapshot_fingerprint", fingerprint);
      return adminApi.activatePolicy(fd);
    },
    onSuccess: async () => {
      setConfirmOpen(false);
      setValidation(null);
      setPreview(null);
      setFile(null);
      setVersion("");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["admin", "policy-history"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "dashboard"] }),
      ]);
      setNotice({ tone: "success", text: "Policy snapshot activated atomically and reconciliation queued." });
    },
    onError: (err) => {
      setConfirmOpen(false);
      setNotice({ tone: "error", text: extractAdminApiError(err).message });
    },
  });

  const historyItems = historyQuery.data?.items ?? historyQuery.data?.history ?? [];
  const canActivate = Boolean(
    file &&
    version.trim().length >= 2 &&
    (preview?.snapshot_fingerprint || validation?.snapshot_fingerprint),
  );

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E01 &bull; LIVE POLICY MANAGEMENT</div>
          <h1>Policy Management</h1>
          <p>Validate, preview open-case impact, and atomically activate replacement policy ZIP snapshots. Never import `policy_cases.csv` into production.</p>
        </div>
        <button type="button" className="admin-btn" disabled={historyQuery.isFetching} onClick={() => void historyQuery.refetch()}>
          <RefreshCw size={14} className={historyQuery.isFetching ? "admin-spin" : ""} /> Refresh History
        </button>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>{notice.text}</span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>Dismiss</button>
        </div>
      )}

      <section className="admin-card">
        <div className="admin-card-header">
          <div>
            <h2>Upload &amp; Validate Policy Snapshot</h2>
            <p>Uses existing `/api/v1/admin/policies/validate`, `/preview`, and `/activate` endpoints</p>
          </div>
        </div>
        <div className="admin-card-body">
          <div className="admin-detail-grid">
            <div className="admin-field">
              <label htmlFor="policy-zip">Policy ZIP Archive</label>
              <input
                id="policy-zip"
                type="file"
                accept=".zip,application/zip"
                className="admin-input"
                style={{ paddingTop: 7 }}
                onChange={(e) => {
                  setFile(e.target.files?.[0] ?? null);
                  setValidation(null);
                  setPreview(null);
                  setConfirmOpen(false);
                }}
              />
            </div>
            <div className="admin-field">
              <label htmlFor="policy-version">Target Policy Version</label>
              <input
                id="policy-version"
                className="admin-input"
                value={version}
                onChange={(e) => setVersion(e.target.value)}
                placeholder="e.g., V2"
              />
            </div>
          </div>

          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 14 }}>
            <button
              type="button"
              className="admin-btn"
              disabled={!file || version.trim().length < 2 || validateMutation.isPending}
              onClick={() => validateMutation.mutate()}
            >
              <Upload size={14} /> {validateMutation.isPending ? "Validating..." : "Validate Snapshot"}
            </button>
            <button
              type="button"
              className="admin-btn primary"
              disabled={!file || version.trim().length < 2 || previewMutation.isPending}
              onClick={() => previewMutation.mutate()}
            >
              <CheckCircle2 size={14} /> {previewMutation.isPending ? "Previewing..." : "Preview Impact"}
            </button>
            <button
              type="button"
              className="admin-btn teal"
              disabled={!canActivate || activateMutation.isPending}
              onClick={() => setConfirmOpen(true)}
            >
              <ShieldCheck size={14} /> Activate Snapshot
            </button>
          </div>

          {validation?.errors && validation.errors.length > 0 && (
            <div className="admin-table-wrap" style={{ marginTop: 16 }}>
              <table className="admin-table">
                <thead>
                  <tr><th>File</th><th>Row</th><th>Field</th><th>Error</th></tr>
                </thead>
                <tbody>
                  {validation.errors.map((err, idx) => (
                    <tr key={idx}>
                      <td className="admin-mono">{err.file || "—"}</td>
                      <td>{err.row ?? "—"}</td>
                      <td>{err.field || "—"}</td>
                      <td>{err.message || err.code}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {preview && (
            <div className="admin-detail-grid" style={{ marginTop: 16 }}>
              <div className="admin-detail-item">
                <span>Changed Departments</span>
                <strong>{Array.isArray(preview.changed_departments) ? preview.changed_departments.length : 0}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Changed Deadlines</span>
                <strong>{Array.isArray(preview.changed_deadlines) ? preview.changed_deadlines.length : 0}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Impacted Open Cases</span>
                <strong>{preview.impacted_open_cases ?? 0}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Cases Requiring Human Review</span>
                <strong>{preview.human_review_cases ?? 0}</strong>
              </div>
            </div>
          )}

          {confirmOpen && (
            <div className="admin-alert warning" style={{ marginTop: 16 }}>
              <span>
                <strong>Confirm Atomic Activation:</strong> Activate policy version <strong>{version.trim()}</strong>? Open grievances will be reconciled safely.
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button type="button" className="admin-btn compact" onClick={() => setConfirmOpen(false)}>Cancel</button>
                <button type="button" className="admin-btn compact teal" disabled={activateMutation.isPending} onClick={() => activateMutation.mutate()}>
                  {activateMutation.isPending ? "Activating..." : "Confirm Activate"}
                </button>
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="admin-card">
        <div className="admin-card-header"><h2>Activation History</h2></div>
        {historyQuery.isLoading ? (
          <div className="admin-loading">Loading policy history...</div>
        ) : historyQuery.isError ? (
          <div className="admin-empty">{extractAdminApiError(historyQuery.error).message}</div>
        ) : historyItems.length === 0 ? (
          <div className="admin-empty">No live policy activations recorded yet.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Revision</th>
                  <th>Categories</th>
                  <th>Departments</th>
                  <th>Fields</th>
                  <th>Activated At</th>
                </tr>
              </thead>
              <tbody>
                {historyItems.map((h, idx) => (
                  <tr key={h.policy_revision || idx}>
                    <td><span className="admin-badge teal">{h.policy_version || "—"}</span></td>
                    <td className="admin-mono">{h.policy_revision ? h.policy_revision.slice(0, 16) : "—"}</td>
                    <td>{h.category_count ?? "—"}</td>
                    <td>{h.department_count ?? "—"}</td>
                    <td>{h.field_count ?? "—"}</td>
                    <td>{formatAdminDateTime(h.activated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
