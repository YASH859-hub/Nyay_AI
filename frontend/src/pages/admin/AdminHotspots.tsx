import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Flame, Layers, RefreshCw, ShieldAlert } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { formatAdminDate, humanizeEnum } from "./adminUi";
import "./admin-pages.css";

function classificationTone(classification: string | undefined): string {
  switch (classification) {
    case "RECURRING_HOTSPOT":
      return "red";
    case "SINGLE_INCIDENT_MULTIPLE_REPORTS":
      return "blue";
    case "SEPARATE_INCIDENTS":
      return "amber";
    default:
      return "gray";
  }
}

export default function AdminHotspots() {
  const [talukaInput, setTalukaInput] = useState("");
  const [categoryInput, setCategoryInput] = useState("");
  const [includeHistory, setIncludeHistory] = useState(true);
  const [appliedFilters, setAppliedFilters] = useState<{
    taluka_name?: string;
    category_id?: string;
    include_history: boolean;
  }>({ include_history: true });

  const query = useQuery({
    queryKey: ["admin", "hotspots", appliedFilters],
    queryFn: () =>
      adminApi.getHotspots({
        ...(appliedFilters.taluka_name ? { taluka_name: appliedFilters.taluka_name } : {}),
        ...(appliedFilters.category_id ? { category_id: appliedFilters.category_id } : {}),
        include_history: appliedFilters.include_history,
      }),
  });

  const data = query.data;
  const episodes = data?.episodes ?? [];
  const hotspotLocalities = data?.hotspot_localities ?? [];
  const rootCauses = data?.possible_root_causes ?? [];
  const inspections = data?.preventive_inspections ?? [];
  const crossCategoryLinks = data?.cross_category_links ?? [];

  const { recurringEpisodes, singleBurstEpisodes } = useMemo(() => {
    const countsByLocality = new Map<string, number>();
    for (const ep of episodes) {
      const key = `${ep.taluka.trim().toLowerCase()}|${ep.locality.trim().toLowerCase()}`;
      countsByLocality.set(key, (countsByLocality.get(key) ?? 0) + 1);
    }

    const recurring: typeof episodes = [];
    const bursts: typeof episodes = [];

    for (const ep of episodes) {
      const key = `${ep.taluka.trim().toLowerCase()}|${ep.locality.trim().toLowerCase()}`;
      const localityEpisodes = countsByLocality.get(key) ?? 1;
      if (localityEpisodes >= 2) {
        recurring.push(ep);
      } else if (ep.report_count >= 2) {
        bursts.push(ep);
      }
    }
    return { recurringEpisodes: recurring, singleBurstEpisodes: bursts };
  }, [episodes]);

  const applyFilters = () => {
    setAppliedFilters({
      taluka_name: talukaInput.trim() || undefined,
      category_id: categoryInput.trim().toUpperCase() || undefined,
      include_history: includeHistory,
    });
  };

  const clearFilters = () => {
    setTalukaInput("");
    setCategoryInput("");
    setIncludeHistory(true);
    setAppliedFilters({ include_history: true });
  };

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E06 &bull; RECURRING HOTSPOT INTELLIGENCE</div>
          <h1>Recurring Hotspots</h1>
          <p>
            Distinguishes single-event duplicate complaint bursts from chronic recurring failures requiring officer-reviewed preventive inspection.
          </p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh Analysis
        </button>
      </div>

      <section className="admin-card">
        <div className="admin-card-body">
          <div className="admin-detail-grid">
            <div className="admin-field">
              <label htmlFor="hotspot-taluka">Taluka Filter (Optional)</label>
              <input
                id="hotspot-taluka"
                className="admin-input"
                value={talukaInput}
                onChange={(e) => setTalukaInput(e.target.value)}
                placeholder="e.g., Nanded"
              />
            </div>
            <div className="admin-field">
              <label htmlFor="hotspot-category">Category ID Filter (Optional)</label>
              <input
                id="hotspot-category"
                className="admin-input"
                value={categoryInput}
                onChange={(e) => setCategoryInput(e.target.value)}
                placeholder="e.g., C003"
              />
            </div>
            <div className="admin-field" style={{ justifyContent: "flex-end" }}>
              <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", marginBottom: 8 }}>
                <input
                  type="checkbox"
                  checked={includeHistory}
                  onChange={(e) => setIncludeHistory(e.target.checked)}
                />
                <span>Include historical records (800-row archive)</span>
              </label>
              <div style={{ display: "flex", gap: 8 }}>
                <button type="button" className="admin-btn primary" onClick={applyFilters}>
                  Apply Filters
                </button>
                <button type="button" className="admin-btn" onClick={clearFilters}>
                  Reset
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>

      {query.isLoading ? (
        <div className="admin-card"><div className="admin-loading">Running hotspot analysis...</div></div>
      ) : query.isError ? (
        <div className="admin-alert error"><span>{extractAdminApiError(query.error).message}</span></div>
      ) : data ? (
        <>
          <section className="admin-kpi-grid">
            <div className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Classification</span>
                <span className="admin-kpi-icon navy"><Flame size={16} /></span>
              </div>
              <div style={{ marginTop: 8 }}>
                <span className={`admin-badge ${classificationTone(data.classification)}`}>
                  {humanizeEnum(data.classification)}
                </span>
              </div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Hotspot Localities</span>
                <span className="admin-kpi-icon red"><Flame size={16} /></span>
              </div>
              <div className="admin-kpi-value">{hotspotLocalities.length}</div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Grouped Episodes</span>
                <span className="admin-kpi-icon amber"><Layers size={16} /></span>
              </div>
              <div className="admin-kpi-value">{episodes.length}</div>
            </div>
            <div className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Preventive Proposals</span>
                <span className="admin-kpi-icon navy"><ShieldAlert size={16} /></span>
              </div>
              <div className="admin-kpi-value">{inspections.length}</div>
            </div>
          </section>

          {data.uncertainty_explanation && (
            <div className="admin-alert warning">
              <span>
                <strong>Uncertainty &amp; Review Policy:</strong> {data.uncertainty_explanation}
                {data.privacy_excluded_count > 0
                  ? ` (${data.privacy_excluded_count} protected/sensitive case(s) excluded to preserve citizen privacy.)`
                  : ""}
              </span>
            </div>
          )}

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>
                <Flame size={15} style={{ verticalAlign: "text-bottom", marginRight: 6, color: "#b42318" }} />
                Preventive Inspection Proposals ({inspections.length})
              </h2>
              <p>Recurring localities flagged for officer review — never auto-dispatched</p>
            </div>
            {inspections.length === 0 ? (
              <div className="admin-empty">No recurring multi-episode hotspots requiring preventive inspection in the current filter.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Recommended Depts</th>
                      <th>Inspection Scope</th>
                      <th>Rationale</th>
                      <th>Review Guard</th>
                    </tr>
                  </thead>
                  <tbody>
                    {inspections.map((item, idx) => (
                      <tr key={`${item.taluka}-${item.locality}-${idx}`}>
                        <td>
                          <strong>{item.locality || "—"}</strong>
                          <span className="admin-subtext">{item.taluka}</span>
                        </td>
                        <td className="admin-mono">{item.recommended_departments.join(", ") || "—"}</td>
                        <td>{item.inspection_scope}</td>
                        <td>{item.rationale}</td>
                        <td>
                          <span className="admin-badge amber">
                            {item.requires_officer_review ? "Officer Review Required" : "Reviewed"}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>
                <AlertTriangle size={15} style={{ verticalAlign: "text-bottom", marginRight: 6, color: "#b54708" }} />
                Possible Root Causes ({rootCauses.length})
              </h2>
              <p>Evidence-backed hypotheses citing case IDs and confidence/uncertainty notes</p>
            </div>
            {rootCauses.length === 0 ? (
              <div className="admin-empty">No root-cause hypotheses generated for the current filter.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Hypothesis</th>
                      <th>Confidence</th>
                      <th>Cross-Category</th>
                      <th>Cited Cases</th>
                      <th>Uncertainty Note</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rootCauses.map((rc, idx) => (
                      <tr key={idx}>
                        <td>{rc.hypothesis}</td>
                        <td><span className={`admin-badge ${rc.confidence_level === "MODERATE" ? "amber" : "gray"}`}>{rc.confidence_level}</span></td>
                        <td>{rc.cross_category_supported ? <span className="admin-badge blue">Yes</span> : "No"}</td>
                        <td className="admin-mono">
                          {rc.supporting_grievance_ids.slice(0, 5).join(", ")}
                          {rc.supporting_grievance_ids.length > 5 ? ` (+${rc.supporting_grievance_ids.length - 5})` : ""}
                        </td>
                        <td>{rc.uncertainty_note}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>Single-Episode Bursts ({singleBurstEpisodes.length})</h2>
              <p>Multiple citizen reports grouped into one active incident (not chronic repeat failures)</p>
            </div>
            {singleBurstEpisodes.length === 0 ? (
              <div className="admin-empty">No isolated multi-report single-episode bursts in the current filter.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Issue Family</th>
                      <th>Categories</th>
                      <th>Reports</th>
                      <th>Date Window</th>
                      <th>Cited Cases</th>
                    </tr>
                  </thead>
                  <tbody>
                    {singleBurstEpisodes.map((ep) => (
                      <tr key={ep.episode_id}>
                        <td>
                          <strong>{ep.locality || "—"}</strong>
                          <span className="admin-subtext">{ep.taluka}</span>
                        </td>
                        <td>{humanizeEnum(ep.issue_family)}</td>
                        <td className="admin-mono">{ep.category_ids.join(", ")}</td>
                        <td><span className="admin-badge blue">{ep.report_count}</span></td>
                        <td>{formatAdminDate(ep.start_date)} – {formatAdminDate(ep.end_date)}</td>
                        <td className="admin-mono">
                          {ep.grievance_ids.slice(0, 4).join(", ")}
                          {ep.grievance_ids.length > 4 ? ` (+${ep.grievance_ids.length - 4})` : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>Recurring Locality Episodes ({recurringEpisodes.length})</h2>
              <p>Repeated episodes in the same area across separate time windows</p>
            </div>
            {recurringEpisodes.length === 0 ? (
              <div className="admin-empty">No multi-episode recurring localities in the current filter.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Issue Family</th>
                      <th>Categories</th>
                      <th>Reports</th>
                      <th>Date Window</th>
                      <th>Earlier Repair</th>
                      <th>Cited Cases</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recurringEpisodes.slice(0, 50).map((ep) => (
                      <tr key={ep.episode_id}>
                        <td>
                          <strong>{ep.locality || "—"}</strong>
                          <span className="admin-subtext">{ep.taluka}</span>
                        </td>
                        <td>{humanizeEnum(ep.issue_family)}</td>
                        <td className="admin-mono">{ep.category_ids.join(", ")}</td>
                        <td><span className="admin-badge red">{ep.report_count}</span></td>
                        <td>{formatAdminDate(ep.start_date)} – {formatAdminDate(ep.end_date)}</td>
                        <td>{ep.was_repaired ? <span className="admin-badge green">Yes</span> : <span className="admin-badge gray">No</span>}</td>
                        <td className="admin-mono">
                          {ep.grievance_ids.slice(0, 4).join(", ")}
                          {ep.grievance_ids.length > 4 ? ` (+${ep.grievance_ids.length - 4})` : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {crossCategoryLinks.length > 0 && (
            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Cross-Category Infrastructure Links ({crossCategoryLinks.length})</h2>
                <p>Related categories recurring in the same locality (e.g., water leaks + road damage)</p>
              </div>
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Categories</th>
                      <th>Explanation</th>
                      <th>Cited Cases</th>
                    </tr>
                  </thead>
                  <tbody>
                    {crossCategoryLinks.map((link, idx) => (
                      <tr key={`${link.taluka}-${link.locality}-${idx}`}>
                        <td>
                          <strong>{link.locality || "—"}</strong>
                          <span className="admin-subtext">{link.taluka}</span>
                        </td>
                        <td className="admin-mono">{link.category_ids.join(", ")}</td>
                        <td>{link.explanation}</td>
                        <td className="admin-mono">{link.supporting_grievance_ids.slice(0, 4).join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      ) : null}
    </div>
  );
}
