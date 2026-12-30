import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowDownToLine, RefreshCw } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function SupervisorReports() {
  const { departmentId } = useSupervisorDepartment();
  const [items,setItems]=useState<StaffGrievanceQueueItem[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState("");

  const load=useCallback(async()=>{
    if(!departmentId){setLoading(false);setError("No authorised supervisor department is available.");return;}
    setLoading(true);setError("");
    try{
      const response=await staffApi.getAllStaffQueue({department_id:departmentId});
      setItems(response.items);
    }catch(caught){setItems([]);setError(supervisorApiErrorMessage(caught,"Unable to load reports data."));}finally{setLoading(false);}
  },[departmentId]);
  useEffect(()=>{void Promise.resolve().then(load);},[load]);

  const metrics=useMemo(()=>{
    const resolved=items.filter((item)=>item.status==="RESOLVED"||item.status==="CLOSED").length;
    const overdue=items.filter((item)=>item.is_overdue).length;
    const sensitive=items.filter((item)=>item.is_sensitive||item.identity_hiding).length;
    const critical=items.filter((item)=>item.priority==="CRITICAL").length;
    const statusEntries=["SUBMITTED","ASSIGNED","IN_PROGRESS","RESOLVED","CLOSED","REOPENED"].map((status)=>({status,value:items.filter((item)=>item.status===status).length}));
    return {resolved,overdue,sensitive,critical,statusEntries,resolutionRate:items.length?Math.round(resolved/items.length*100):0};
  },[items]);
  const maxStatus=Math.max(1,...metrics.statusEntries.map((entry)=>entry.value));

  function exportCsv(){
    const rows=[["Tracking number","Category","Status","Priority","Submitted","Overdue"],...items.map((item)=>[item.tracking_number,item.category,item.status,item.priority,item.submitted_at,item.is_overdue?"Yes":"No"])];
    const csv=rows.map((row)=>row.map((value)=>`"${String(value).replace(/"/g,'""')}"`).join(",")).join("\r\n");
    const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));const anchor=document.createElement("a");anchor.href=url;anchor.download="nyay-saathi-supervisor-report.csv";anchor.click();URL.revokeObjectURL(url);
  }

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">OPERATIONAL INSIGHTS</div><h1>Reports &amp; <span>Analytics</span></h1><p>Metrics calculated only from the live authorised department queue.</p></div><div className="supervisor-header-actions"><button className="supervisor-button" onClick={()=>void load()} disabled={loading}><RefreshCw size={15}/>Refresh</button><button className="supervisor-button primary" onClick={exportCsv} disabled={!items.length}><ArrowDownToLine size={15}/>Export CSV</button></div></header>
      {error&&<div className="supervisor-alert"><AlertTriangle size={18}/><span>{error}</span><button onClick={()=>void load()}>Retry</button></div>}
      <section className="supervisor-metric-grid"><article className="supervisor-metric"><div className="supervisor-metric-top"><span>Loaded records</span></div><strong>{loading||error?"—":items.length}</strong><small>Authorised queue records</small></article><article className="supervisor-metric"><div className="supervisor-metric-top"><span>Resolved / closed</span></div><strong>{loading||error?"—":metrics.resolved}</strong><small>{loading||error?"Data unavailable":`${metrics.resolutionRate}% resolution share`}</small></article><article className="supervisor-metric"><div className="supervisor-metric-top"><span>Overdue</span></div><strong>{loading||error?"—":metrics.overdue}</strong><small>SLA breach in loaded records</small></article><article className="supervisor-metric"><div className="supervisor-metric-top"><span>Critical / sensitive</span></div><strong>{loading||error?"—":metrics.critical}</strong><small>{loading||error?"Data unavailable":`${metrics.sensitive} sensitive records`}</small></article></section>
      {error?<section className="supervisor-panel"><div className="supervisor-empty"><AlertTriangle size={24}/><h3>Analytics unavailable</h3><p>Retry to load current authorised department records.</p></div></section>:<section className="supervisor-report-grid"><article className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Workflow status distribution</h2><p>Loaded department records</p></div></div>{loading?<div className="supervisor-loading-state">Loading report data...</div>:<div className="supervisor-chart-bars">{metrics.statusEntries.map((entry)=><div className="supervisor-chart-bar" key={entry.status} style={{height:`${entry.value/maxStatus*140}px`}} title={`${entry.status}: ${entry.value}`}><span>{entry.value}</span></div>)}</div>}</article><article className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Status summary</h2><p>Live counts</p></div></div>{loading?<div className="supervisor-loading-state">Loading report data...</div>:<div style={{padding:"16px"}}>{metrics.statusEntries.map((entry)=><div className="supervisor-key-value" key={entry.status}><span>{entry.status.replace("_"," ")}</span><strong>{entry.value}</strong></div>)}</div>}</article></section>}
    </main>
  );
}
