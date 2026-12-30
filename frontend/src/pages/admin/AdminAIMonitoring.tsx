import { useQuery } from "@tanstack/react-query";
import { Activity, RefreshCw, ShieldAlert } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminAIMonitoring() {
  const query = useQuery({
    queryKey: ["admin", "ai-monitoring"],
    queryFn: adminApi.getAIMonitoring,
  });
  const d = query.data;

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">A01–A06 TELEMETRY &amp; E02 SECURITY GUARDRAILS</div>
          <h1>AI Monitoring</h1>
          <p>Recorded execution telemetry from `AI_SYSTEM` audit tables and sanitized guardrail events (no prompts, secrets, or transcripts exposed).</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {query.isLoading ? (
        <div className="admin-card"><div className="admin-loading">Loading AI telemetry...</div></div>
      ) : query.isError ? (
        <div className="admin-alert error"><span>{extractAdminApiError(query.error).message}</span></div>
      ) : d ? (
        <>
          {!d.telemetry_available && (
            <div className="admin-alert warning">
              <span>AI audit tables (`app.ai_execution_runs`, Migration 012) are not yet available in this database.</span>
            </div>
          )}

          <section className="admin-kpi-grid">
            <div className="admin-kpi-card">
              <div className="admin-kpi-top"><span>Total AI Runs</span><span className="admin-kpi-icon navy"><Activity size={16} /></span></div>
              <div className="admin-kpi-value">{d.total_runs}</div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top"><span>LLM Provider</span></div>
              <div className="admin-kpi-value" style={{ fontSize: 20, textTransform: "uppercase" }}>{d.llm_provider}</div>
              <div className="admin-kpi-foot">Embedding: {d.embedding_provider}</div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top"><span>Location Geocoder</span></div>
              <div className="admin-kpi-value" style={{ fontSize: 20 }}>{d.location_enabled ? "ENABLED" : "DISABLED"}</div>
              <div className="admin-kpi-foot">Langfuse: {d.langfuse_enabled ? "Enabled" : "Disabled"}</div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top"><span>Security / Guardrail Events</span><span className="admin-kpi-icon red"><ShieldAlert size={16} /></span></div>
              <div className="admin-kpi-value">{d.security_events.length}</div>
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header"><h2>Per-Agent Performance (A01–A06)</h2></div>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Agent</th>
                    <th>Role</th>
                    <th>Executions</th>
                    <th>Successes</th>
                    <th>Failures</th>
                    <th>Fallbacks</th>
                    <th>Human Review Flags</th>
                    <th>Avg Latency</th>
                  </tr>
                </thead>
                <tbody>
                  {d.agent_metrics.map((m) => (
                    <tr key={m.agent_id}>
                      <td><span className="admin-badge teal">{m.agent_id}</span></td>
                      <td><strong>{m.agent_name}</strong></td>
                      <td>{m.executions}</td>
                      <td>{m.successes}</td>
                      <td style={{ color: m.failures > 0 ? "#b42318" : undefined }}>{m.failures}</td>
                      <td>{m.fallbacks}</td>
                      <td>{m.human_review_flags}</td>
                      <td>{m.avg_latency_ms !== null ? `${m.avg_latency_ms} ms` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>E02 Sanitized Security &amp; Guardrail Events</h2>
              <p>Blocked unauthorized calls, prompt-injection reason codes, and fallbacks (raw text excluded)</p>
            </div>
            {d.security_events.length === 0 ? (
              <div className="admin-empty">No denied, vetoed, or fallback events recorded.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Trace ID</th>
                      <th>Event Type</th>
                      <th>Outcome</th>
                      <th>Reason Code</th>
                      <th>Occurred</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.security_events.map((ev) => (
                      <tr key={ev.event_id}>
                        <td className="admin-mono">{ev.trace_id}</td>
                        <td>{humanizeEnum(ev.event_type)}</td>
                        <td><span className={`admin-badge ${statusBadgeTone(ev.outcome)}`}>{ev.outcome}</span></td>
                        <td className="admin-mono">{ev.reason_code || "—"}</td>
                        <td>{formatAdminDateTime(ev.occurred_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}
