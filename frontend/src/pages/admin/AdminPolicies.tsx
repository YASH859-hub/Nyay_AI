import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, RefreshCw, ShieldCheck, Upload } from "lucide-react";
import {
  adminApi,
  extractAdminApiError,
  type AdminPolicyPreviewResponse,
  type AdminPolicyValidationResponse,
  type PolicyValidationErrorItem,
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

  // Monotonically incremented whenever selected file or target version changes so
  // late async validation/preview responses can never restore stale state.
  const selectionEpochRef = useRef(0);

  const historyQuery = useQuery({
    queryKey: ["admin", "policy-history"],
    queryFn: () => adminApi.getPolicyHistory(50),
  });

  const invalidateDraftState = () => {
    selectionEpochRef.current += 1;
    setValidation(null);
    setPreview(null);
    setConfirmOpen(false);
  };

  const buildForm = () => {
    if (!file || !version.trim()) {
      throw new Error("Select a policy ZIP archive and specify a target version.");
    }
    const fd = new FormData();
    fd.append("archive", file);
    fd.append("version", version.trim());
    return fd;
  };

  const validateMutation = useMutation({
    mutationFn: async () => {
      const epoch = selectionEpochRef.current;
      const res = await adminApi.validatePolicy(buildForm());
      return { epoch, res };
    },
    onSuccess: ({ epoch, res }) => {
      if (epoch !== selectionEpochRef.current) return;
      setValidation(res);
      setPreview(null);
      setConfirmOpen(false);
      setNotice({
        tone: res.valid ? "success" : "warning",
        text: res.valid
          ? `Policy archive ${res.requested_version} validated cleanly (${res.category_count} categories, ${res.department_count} departments, ${res.field_count} fields, ${res.local_rule_count} local rules).`
          : `Validation rejected ${res.requested_version} with ${res.errors.length} error(s). Active policy ${res.active_version} remains unchanged.`,
      });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const previewMutation = useMutation({
    mutationFn: async () => {
      const epoch = selectionEpochRef.current;
      const res = await adminApi.previewPolicy(buildForm());
      return { epoch, res };
    },
    onSuccess: ({ epoch, res }) => {
      if (epoch !== selectionEpochRef.current) return;
      setPreview(res);
      setConfirmOpen(false);
      setNotice({
        tone: res.valid ? "success" : "warning",
        text: res.valid
          ? `Impact preview ready for ${res.requested_version} against active ${res.current_version} (${res.current_revision}). Review changes before activating.`
          : `Preview rejected ${res.requested_version}. Resolve the validation errors below before activation.`,
      });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const expectedRevision =
    (preview?.valid && preview.current_revision?.trim()) ||
    historyQuery.data?.active_revision?.trim() ||
    "";
  const expectedFingerprint =
    (preview?.valid && preview.snapshot_fingerprint?.trim()) || "";

  const canActivate = Boolean(
    file &&
      version.trim().length >= 2 &&
      preview?.valid === true &&
      expectedRevision.length > 0 &&
      expectedFingerprint.length > 0 &&
      !validateMutation.isPending &&
      !previewMutation.isPending,
  );

  const activateMutation = useMutation({
    mutationFn: () => {
      if (!preview?.valid || !expectedRevision || !expectedFingerprint) {
        throw new Error(
          "A valid impact preview with authoritative policy revision and snapshot fingerprint is required before activation.",
        );
      }
      const fd = buildForm();
      fd.append("expected_policy_revision", expectedRevision);
      fd.append("expected_snapshot_fingerprint", expectedFingerprint);
      return adminApi.activatePolicy(fd);
    },
    onSuccess: async (res) => {
      setConfirmOpen(false);
      invalidateDraftState();
      setFile(null);
      setVersion("");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["admin", "policy-history"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "dashboard"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "grievances"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "audit-logs"] }),
      ]);
      setNotice({
        tone: "success",
        text: res.idempotent_replay
          ? `Idempotent replay confirmed: policy ${res.active_version} (${res.policy_revision}) was already active.`
          : `Activated ${res.active_version} (${res.policy_revision}) from ${res.previous_version}. Affected open cases: ${res.affected_open_cases}.`,
      });
    },
    onError: (err) => {
      const parsed = extractAdminApiError(err);
      setConfirmOpen(false);
      if (parsed.status === 409) {
        setPreview(null);
        void queryClient.invalidateQueries({ queryKey: ["admin", "policy-history"] });
        setNotice({
          tone: "warning",
          text: `${parsed.message} Policy revision changed—run a fresh Preview Impact before activating.`,
        });
        return;
      }
      setNotice({ tone: "error", text: parsed.message });
    },
  });

  const historyItems = historyQuery.data?.items ?? [];
  const activeVersion = historyQuery.data?.active_version ?? null;
  const activeRevision = historyQuery.data?.active_revision ?? null;
  const displayedErrors: PolicyValidationErrorItem[] =
    (preview && !preview.valid && preview.errors.length > 0
      ? preview.errors
      : validation?.errors) ?? [];

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E01 &bull; LIVE POLICY MANAGEMENT</div>
          <h1>Policy Management</h1>
          <p>
            Validate, preview open-case impact, and atomically activate replacement policy ZIP snapshots. Never import <code>policy_cases.csv</code> into production.
          </p>
        </div>
        <button
          type="button"
          className="admin-btn"
          disabled={historyQuery.isFetching}
          onClick={() => void historyQuery.refetch()}
        >
          <RefreshCw size={14} className={historyQuery.isFetching ? "admin-spin" : ""} /> Refresh History
        </button>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>{notice.text}</span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      <section className="admin-card">
        <div className="admin-card-header">
          <div>
            <h2>Current Authoritative Policy</h2>
            <p>Active snapshot enforced by deterministic backend routing and SLA evaluation</p>
          </div>
        </div>
        <div className="admin-card-body">
          {historyQuery.isLoading ? (
            <div className="admin-loading">Loading active policy metadata...</div>
          ) : historyQuery.isError ? (
            <div className="admin-empty">{extractAdminApiError(historyQuery.error).message}</div>
          ) : (
            <div className="admin-detail-grid">
              <div className="admin-detail-item">
                <span>Active Policy Version</span>
                <strong>{activeVersion ?? "Unavailable"}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Active Policy Revision</span>
                <strong className="admin-mono">{activeRevision ?? "Unavailable"}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Recorded Activations</span>
                <strong>{historyItems.length}</strong>
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="admin-card">
        <div className="admin-card-header">
          <div>
            <h2>Upload &amp; Validate Policy Snapshot</h2>
            <p>Uses authoritative <code>/api/v1/admin/policies/validate</code>, <code>/preview</code>, and <code>/activate</code> endpoints</p>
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
                  invalidateDraftState();
                }}
              />
            </div>
            <div className="admin-field">
              <label htmlFor="policy-version">Target Policy Version</label>
              <input
                id="policy-version"
                className="admin-input"
                value={version}
                onChange={(e) => {
                  setVersion(e.target.value);
                  invalidateDraftState();
                }}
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

          {validation && (
            <div className="admin-detail-grid" style={{ marginTop: 16 }}>
              <div className="admin-detail-item">
                <span>Requested Version</span>
                <strong>{validation.requested_version}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Validation Status</span>
                <strong>{validation.valid ? "VALID" : "REJECTED"}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Departments</span>
                <strong>{validation.department_count}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Categories</span>
                <strong>{validation.category_count}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Dynamic Fields</span>
                <strong>{validation.field_count}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Local Rules</span>
                <strong>{validation.local_rule_count}</strong>
              </div>
            </div>
          )}

          {displayedErrors.length > 0 && (
            <div className="admin-table-wrap" style={{ marginTop: 16 }}>
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>File</th>
                    <th>CSV Line</th>
                    <th>Identifier</th>
                    <th>Code</th>
                    <th>Cause</th>
                  </tr>
                </thead>
                <tbody>
                  {displayedErrors.map((err, idx) => (
                    <tr key={`${err.file}-${err.line ?? "x"}-${err.code}-${idx}`}>
                      <td className="admin-mono">{err.file}</td>
                      <td>{err.line ?? "—"}</td>
                      <td className="admin-mono">{err.identifier ?? "—"}</td>
                      <td><span className="admin-badge red">{err.code}</span></td>
                      <td>{err.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {preview && preview.valid && (
            <div className="admin-detail-grid" style={{ marginTop: 16 }}>
              <div className="admin-detail-item">
                <span>Current Revision</span>
                <strong className="admin-mono">{preview.current_revision}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Affected Open Cases</span>
                <strong>{preview.affected_open_cases}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Routing Changes</span>
                <strong>{preview.routing_changes}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Deadline Changes</span>
                <strong>{preview.deadline_changes}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Review Changes</span>
                <strong>{preview.review_changes}</strong>
              </div>
              <div className="admin-detail-item">
                <span>Follow-ups Required</span>
                <strong>{preview.follow_ups_required}</strong>
              </div>
            </div>
          )}

          {confirmOpen && preview?.valid && (
            <div className="admin-alert warning" style={{ marginTop: 16 }}>
              <span>
                <strong>Confirm Atomic Activation:</strong> Activate policy version{" "}
                <strong>{preview.requested_version}</strong> replacing{" "}
                <strong>{preview.current_version}</strong> (<code>{expectedRevision}</code>)?{" "}
                {preview.affected_open_cases} open case(s) will be reconciled safely.
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="admin-btn compact"
                  onClick={() => setConfirmOpen(false)}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="admin-btn compact teal"
                  disabled={activateMutation.isPending}
                  onClick={() => activateMutation.mutate()}
                >
                  {activateMutation.isPending ? "Activating..." : "Confirm Activate"}
                </button>
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="admin-card">
        <div className="admin-card-header">
          <h2>Activation History</h2>
        </div>
        {historyQuery.isLoading ? (
          <div className="admin-loading">Loading policy history...</div>
        ) : historyQuery.isError ? (
          <div className="admin-empty">{extractAdminApiError(historyQuery.error).message}</div>
        ) : historyItems.length === 0 ? (
          <div className="admin-empty">
            No replacement policy activations recorded yet. Active baseline is{" "}
            <strong>{activeVersion ?? "V1"}</strong> ({activeRevision ?? "baseline"}).
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Revision</th>
                  <th>Status</th>
                  <th>Affected Open</th>
                  <th>Routing</th>
                  <th>Deadlines</th>
                  <th>Review</th>
                  <th>Follow-ups</th>
                  <th>Occurred At</th>
                </tr>
              </thead>
              <tbody>
                {historyItems.map((h) => (
                  <tr key={h.event_id}>
                    <td><span className="admin-badge teal">{h.policy_version}</span></td>
                    <td className="admin-mono">{h.policy_revision}</td>
                    <td><span className="admin-badge blue">{h.status}</span></td>
                    <td>{h.affected_open_cases}</td>
                    <td>{h.routing_changes}</td>
                    <td>{h.deadline_changes}</td>
                    <td>{h.review_changes}</td>
                    <td>{h.follow_ups_required}</td>
                    <td>{formatAdminDateTime(h.occurred_at)}</td>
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
