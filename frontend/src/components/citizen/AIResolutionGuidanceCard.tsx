import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Cpu,
  History,
  LockKeyhole,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import type { CitizenAIResolutionGuidance } from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language } from "../../i18n/translations";
import SpeakButton from "./SpeakButton";

type Props = {
  guidance: CitizenAIResolutionGuidance | null;
  loading: boolean;
  error?: string;
  grievanceLanguage?: Language;
  onRefresh?: () => void;
};

function riskBadgeStyle(risk?: string | null): { bg: string; color: string; border: string } {
  switch (risk) {
    case "CRITICAL":
      return { bg: "#fef2f2", color: "#991b1b", border: "#fecaca" };
    case "HIGH":
      return { bg: "#fff7ed", color: "#9a3412", border: "#fed7aa" };
    case "MEDIUM":
      return { bg: "#fefce8", color: "#854d0e", border: "#fde68a" };
    default:
      return { bg: "#ecfdf5", color: "#065f46", border: "#a7f3d0" };
  }
}

export default function AIResolutionGuidanceCard({
  guidance,
  loading,
  error,
  grievanceLanguage,
  onRefresh,
}: Props) {
  const { language } = useLanguage();
  const preferredLang = grievanceLanguage ?? language;
  if (loading) {
    return (
      <div
        style={{
          margin: "16px 0",
          padding: "16px",
          borderRadius: 12,
          background: "#f0f7ff",
          border: "1px solid #bfdbfe",
          color: "#1e3a8a",
          display: "flex",
          alignItems: "center",
          gap: 10,
        }}
      >
        <RefreshCw size={16} className="saathi-spin" />
        <div>
          <strong style={{ display: "block", fontSize: "0.94rem" }}>
            Running Saathi 6-Agent AI Analysis (A01–A06)...
          </strong>
          <small style={{ color: "#3b82f6" }}>
            Checking policy, historical precedents, nearby active issues, SLA prediction, and resolution plan.
          </small>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div
        style={{
          margin: "16px 0",
          padding: "12px 14px",
          borderRadius: 12,
          background: "#fef2f2",
          border: "1px solid #fecaca",
          color: "#991b1b",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
          flexWrap: "wrap",
        }}
      >
        <span style={{ fontSize: "0.88rem" }}>{error}</span>
        {onRefresh && (
          <button
            type="button"
            onClick={onRefresh}
            style={{
              padding: "5px 10px",
              borderRadius: 8,
              border: "1px solid #fca5a5",
              background: "#fff",
              color: "#991b1b",
              cursor: "pointer",
              fontSize: "0.82rem",
              fontWeight: 600,
            }}
          >
            Retry
          </button>
        )}
      </div>
    );
  }

  if (!guidance) return null;

  if (guidance.is_sensitive) {
    return (
      <div
        style={{
          margin: "16px 0",
          padding: "14px 16px",
          borderRadius: 12,
          background: "#fefce8",
          border: "1px solid #fde68a",
          color: "#92400e",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
          <LockKeyhole size={16} />
          <strong>Protected Grievance — Direct Officer Handling</strong>
        </div>
        <p style={{ margin: 0, fontSize: "0.9rem", lineHeight: 1.5 }}>
          {guidance.advisory_note}
        </p>
        <div style={{ marginTop: 10 }}>
          <SpeakButton
            compact
            preferredLanguage={preferredLang}
            text={`${guidance.advisory_note} Official SLA target: ${guidance.expected_sla_days} day(s). Department: ${guidance.department_name}.`}
          />
        </div>
        <small style={{ display: "block", marginTop: 8, color: "#78350f" }}>
          Official SLA target: {guidance.expected_sla_days} day(s) · Department: {guidance.department_name}
        </small>
      </div>
    );
  }

  const pred = guidance.prediction;
  const riskStyle = riskBadgeStyle(pred?.risk_level);
  const modeLabel =
    guidance.synthesis_mode === "LLM_GROUNDED" ? "Gemini-Grounded" : "Policy-Grounded";

  return (
    <section
      style={{
        margin: "16px 0",
        padding: "16px",
        borderRadius: 12,
        background: "#f8fbff",
        border: "1px solid #bfdbfe",
        color: "#0f172a",
      }}
    >
      {/* Header */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
          flexWrap: "wrap",
          marginBottom: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Sparkles size={18} color="#1d4ed8" />
          <strong style={{ fontSize: "1rem", color: "#1e3a8a" }}>
            Saathi Multi-Agent AI Analysis &amp; Predicted Resolution
          </strong>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <SpeakButton
            compact
            preferredLanguage={preferredLang}
            text={[
              guidance.problem_assessment || "",
              guidance.suggested_resolution || "",
              guidance.estimated_timeline_note || "",
              guidance.citizen_next_steps.length > 0
                ? `Next steps: ${guidance.citizen_next_steps.join(". ")}.`
                : "",
              guidance.advisory_note,
            ]
              .filter(Boolean)
              .join(" ")}
          />
          <span
            style={{
              fontSize: "0.75rem",
              fontWeight: 700,
              padding: "3px 8px",
              borderRadius: 999,
              background:
                guidance.synthesis_mode === "LLM_GROUNDED" ? "#dbeafe" : "#e2e8f0",
              color:
                guidance.synthesis_mode === "LLM_GROUNDED" ? "#1e40af" : "#334155",
            }}
          >
            {modeLabel}
          </span>
          {onRefresh && (
            <button
              type="button"
              onClick={onRefresh}
              title="Re-run 6-agent AI analysis"
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 4,
                padding: "4px 9px",
                borderRadius: 8,
                border: "1px solid #bfdbfe",
                background: "#fff",
                color: "#1e40af",
                cursor: "pointer",
                fontSize: "0.78rem",
                fontWeight: 600,
              }}
            >
              <RefreshCw size={12} /> Refresh
            </button>
          )}
        </div>
      </div>

      {/* Prediction Metrics Strip (A03 / A04 / A05) */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(135px, 1fr))",
          gap: 8,
          marginBottom: 14,
        }}
      >
        <div style={{ padding: "10px", borderRadius: 10, background: "#fff", border: "1px solid #e2e8f0" }}>
          <small style={{ color: "#64748b", display: "block", fontSize: "0.72rem", fontWeight: 600 }}>
            OFFICIAL SLA
          </small>
          <strong style={{ fontSize: "0.95rem", color: "#0f172a" }}>
            {guidance.expected_sla_days} day(s)
          </strong>
        </div>

        <div style={{ padding: "10px", borderRadius: 10, background: "#fff", border: "1px solid #e2e8f0" }}>
          <small style={{ color: "#64748b", display: "block", fontSize: "0.72rem", fontWeight: 600 }}>
            <Clock3 size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />
            PREDICTED TIME (A05)
          </small>
          <strong style={{ fontSize: "0.95rem", color: "#1d4ed8" }}>
            {pred?.prediction_available && pred.predicted_resolution_days != null
              ? `~${pred.predicted_resolution_days.toFixed(1)} day(s)`
              : "Within SLA"}
          </strong>
        </div>

        <div
          style={{
            padding: "10px",
            borderRadius: 10,
            background: riskStyle.bg,
            border: `1px solid ${riskStyle.border}`,
          }}
        >
          <small style={{ color: riskStyle.color, display: "block", fontSize: "0.72rem", fontWeight: 700 }}>
            SLA RISK
          </small>
          <strong style={{ fontSize: "0.95rem", color: riskStyle.color }}>
            {pred?.risk_level || "STANDARD"}
            {pred?.on_time_probability_pct != null ? ` · ${pred.on_time_probability_pct}% on-time` : ""}
          </strong>
        </div>

        <div style={{ padding: "10px", borderRadius: 10, background: "#fff", border: "1px solid #e2e8f0" }}>
          <small style={{ color: "#64748b", display: "block", fontSize: "0.72rem", fontWeight: 600 }}>
            <History size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />
            PRECEDENTS (A03)
          </small>
          <strong style={{ fontSize: "0.95rem", color: "#0f172a" }}>
            {guidance.historical_precedents_used} matched
            {pred?.historical_sample_size ? ` (${pred.historical_sample_size} cohort)` : ""}
          </strong>
        </div>

        <div
          style={{
            padding: "10px",
            borderRadius: 10,
            background: guidance.is_recurring_area_issue ? "#fff7ed" : "#fff",
            border: guidance.is_recurring_area_issue ? "1px solid #fed7aa" : "1px solid #e2e8f0",
          }}
        >
          <small style={{ color: "#64748b", display: "block", fontSize: "0.72rem", fontWeight: 600 }}>
            {guidance.is_recurring_area_issue && (
              <AlertTriangle size={11} style={{ verticalAlign: "-1px", marginRight: 3, color: "#c2410c" }} />
            )}
            AREA PATTERN (A04)
          </small>
          <strong style={{ fontSize: "0.92rem", color: guidance.is_recurring_area_issue ? "#9a3412" : "#0f172a" }}>
            {guidance.is_recurring_area_issue
              ? `Recurring (${guidance.related_active_cases_count} active)`
              : "Individual Case"}
          </strong>
        </div>
      </div>

      {/* 6-Agent Pipeline Execution Strip */}
      {guidance.agent_pipeline.length > 0 && (
        <div style={{ marginBottom: 14 }}>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 6,
              fontSize: "0.78rem",
              fontWeight: 700,
              color: "#334155",
              marginBottom: 8,
              textTransform: "uppercase",
              letterSpacing: "0.03em",
            }}
          >
            <Cpu size={14} color="#1d4ed8" /> 6-Agent Pipeline Trace
          </div>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))",
              gap: 6,
            }}
          >
            {guidance.agent_pipeline.map((agent) => (
              <div
                key={agent.agent_id}
                style={{
                  padding: "8px 10px",
                  borderRadius: 8,
                  background: "#fff",
                  border: "1px solid #dbeafe",
                  fontSize: "0.8rem",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, marginBottom: 3 }}>
                  <span style={{ fontWeight: 700, color: "#1e40af" }}>
                    {agent.agent_id} · {agent.label}
                  </span>
                  <span
                    style={{
                      fontSize: "0.66rem",
                      fontWeight: 700,
                      padding: "1px 6px",
                      borderRadius: 999,
                      background: "#eff6ff",
                      color: "#1d4ed8",
                    }}
                  >
                    {agent.status}
                  </span>
                </div>
                <span style={{ color: "#475569", lineHeight: 1.35, display: "block" }}>
                  {agent.summary}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Problem Assessment */}
      {(guidance.problem_assessment || guidance.suggested_resolution) && (
        <div
          style={{
            marginBottom: 14,
            padding: "12px 14px",
            borderRadius: 10,
            background: "#fff",
            border: "1px solid #e2e8f0",
          }}
        >
          <strong style={{ display: "block", fontSize: "0.86rem", color: "#1e3a8a", marginBottom: 5 }}>
            Case Assessment
          </strong>
          <p style={{ margin: 0, fontSize: "0.9rem", color: "#1e293b", lineHeight: 1.55 }}>
            {guidance.problem_assessment || guidance.suggested_resolution}
          </p>
        </div>
      )}

      {/* Step-by-Step Resolution Plan */}
      {guidance.resolution_steps.length > 0 && (
        <div style={{ marginBottom: 14 }}>
          <strong style={{ display: "block", fontSize: "0.88rem", color: "#1e3a8a", marginBottom: 8 }}>
            Predicted Step-by-Step Resolution Plan
          </strong>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {guidance.resolution_steps.map((step) => (
              <div
                key={step.step_number}
                style={{
                  display: "flex",
                  gap: 10,
                  padding: "10px 12px",
                  borderRadius: 10,
                  background: "#fff",
                  border: "1px solid #dbeafe",
                }}
              >
                <div
                  style={{
                    width: 26,
                    height: 26,
                    borderRadius: 999,
                    background: "#1d4ed8",
                    color: "#fff",
                    fontSize: "0.8rem",
                    fontWeight: 700,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    flexShrink: 0,
                  }}
                >
                  {step.step_number}
                </div>
                <div style={{ flex: 1 }}>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                      flexWrap: "wrap",
                      marginBottom: 4,
                    }}
                  >
                    <strong style={{ fontSize: "0.9rem", color: "#0f172a" }}>
                      {step.title}
                    </strong>
                    <span
                      style={{
                        fontSize: "0.72rem",
                        fontWeight: 600,
                        padding: "2px 8px",
                        borderRadius: 999,
                        background: "#eff6ff",
                        color: "#1e40af",
                      }}
                    >
                      {step.responsible_party}
                    </span>
                  </div>
                  <p style={{ margin: 0, fontSize: "0.86rem", color: "#334155", lineHeight: 1.5 }}>
                    {step.detail}
                  </p>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Timeline Forecast Note */}
      {guidance.estimated_timeline_note && (
        <div
          style={{
            marginBottom: 12,
            padding: "9px 12px",
            borderRadius: 8,
            background: "#eff6ff",
            border: "1px solid #bfdbfe",
            fontSize: "0.84rem",
            color: "#1e3a8a",
          }}
        >
          <strong>Timeline Forecast: </strong>
          {guidance.estimated_timeline_note}
        </div>
      )}

      {/* Citizen Next Steps & Preventive Measures */}
      {(guidance.citizen_next_steps.length > 0 || guidance.preventive_measures.length > 0) && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
            gap: 10,
            marginBottom: 12,
          }}
        >
          {guidance.citizen_next_steps.length > 0 && (
            <div style={{ padding: "10px 12px", borderRadius: 10, background: "#fff", border: "1px solid #e2e8f0" }}>
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: "0.84rem", color: "#065f46", marginBottom: 6 }}>
                <CheckCircle2 size={14} /> What You Can Do Next
              </strong>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: "0.83rem", color: "#334155", lineHeight: 1.5 }}>
                {guidance.citizen_next_steps.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            </div>
          )}

          {guidance.preventive_measures.length > 0 && (
            <div style={{ padding: "10px 12px", borderRadius: 10, background: "#fff", border: "1px solid #e2e8f0" }}>
              <strong style={{ display: "flex", alignItems: "center", gap: 6, fontSize: "0.84rem", color: "#1e3a8a", marginBottom: 6 }}>
                <ShieldCheck size={14} /> Preventive &amp; Root-Cause Measures
              </strong>
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: "0.83rem", color: "#334155", lineHeight: 1.5 }}>
                {guidance.preventive_measures.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* V9 Accountability Footer */}
      <small style={{ color: "#475569", display: "block", fontSize: "0.78rem", lineHeight: 1.45 }}>
        <ShieldCheck size={12} style={{ verticalAlign: "-2px", marginRight: 4, color: "#1d4ed8" }} />
        {guidance.advisory_note}
      </small>
    </section>
  );
}
