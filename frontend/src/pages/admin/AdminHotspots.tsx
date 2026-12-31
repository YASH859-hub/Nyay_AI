import { useQuery } from "@tanstack/react-query";
import { Flame, RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError, type HotspotItem } from "../../api/admin";
import { formatAdminDate } from "./adminUi";
import "./admin-pages.css";

export default function AdminHotspots() {
  const query = useQuery({
    queryKey: ["admin", "hotspots"],
    queryFn: () => adminApi.getHotspots(),
  });

  const data = query.data;
  const recurring: HotspotItem[] = data?.recurring_hotspots ?? data?.hotspots ?? [];
  const bursts: HotspotItem[] = data?.single_burst_incidents ?? [];

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E06 &bull; RECURRING HOTSPOT INTELLIGENCE</div>
          <h1>Recurring Hotspots</h1>
          <p>
            Distinguishes single-event duplicate complaint bursts from chronic recurring failures requiring preventive inspection.
          </p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh Analysis
        </button>
      </div>

      {query.isLoading ? (
        <div className="admin-card"><div className="admin-loading">Running hotspot analysis...</div></div>
      ) : query.isError ? (
        <div className="admin-alert error"><span>{extractAdminApiError(query.error).message}</span></div>
      ) : (
        <>
          <section className="admin-card">
            <div className="admin-card-header">
              <h2><Flame size={15} style={{ verticalAlign: "text-bottom", marginRight: 6, color: "#b42318" }} />Recurring Hotspots ({recurring.length})</h2>
            </div>
            {recurring.length === 0 ? (
              <div className="admin-empty">No recurring multi-episode hotspots detected in the current window.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Category</th>
                      <th>Episodes</th>
                      <th>Reports</th>
                      <th>Possible Root Cause</th>
                      <th>Recommendation</th>
                      <th>Last Seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recurring.map((h, idx) => (
                      <tr key={h.hotspot_id || idx}>
                        <td><strong>{h.locality || h.taluka_name || "—"}</strong><span className="admin-subtext">{h.taluka_name}</span></td>
                        <td>{h.category_name || h.category_id || "—"}</td>
                        <td><span className="admin-badge red">{h.episode_count ?? 1}</span></td>
                        <td>{h.grievance_count ?? 0}</td>
                        <td>{(h.possible_root_causes ?? []).join("; ") || h.uncertainty_note || "Inspection required"}</td>
                        <td>{h.recommended_action || "Schedule preventive field inspection"}</td>
                        <td>{formatAdminDate(h.last_occurred_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="admin-card">
            <div className="admin-card-header">
              <h2>Single-Episode Bursts ({bursts.length})</h2>
              <p>Multiple reports about the same active incident (not chronic repeat failures)</p>
            </div>
            {bursts.length === 0 ? (
              <div className="admin-empty">No single-episode bursts identified.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Area</th>
                      <th>Category</th>
                      <th>Reports</th>
                      <th>Classification</th>
                    </tr>
                  </thead>
                  <tbody>
                    {bursts.map((b, idx) => (
                      <tr key={b.hotspot_id || idx}>
                        <td>{b.locality || b.taluka_name || "—"}</td>
                        <td>{b.category_name || b.category_id || "—"}</td>
                        <td>{b.grievance_count ?? 0}</td>
                        <td><span className="admin-badge blue">{b.classification || "SINGLE_INCIDENT"}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
