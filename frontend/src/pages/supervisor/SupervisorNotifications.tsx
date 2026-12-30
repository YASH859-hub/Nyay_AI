import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Bell, CheckCheck, RefreshCw } from "lucide-react";
import { STAFF_NOTIFICATION_UNREAD_EVENT, staffNotificationApi, type StaffNotification, type StaffNotificationUnreadEventDetail } from "../../api/staff-notifications";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function SupervisorNotifications(){
  const [items,setItems]=useState<StaffNotification[]>([]);
  const [unread,setUnread]=useState<number|null>(null);
  const [filter,setFilter]=useState<"all"|"unread">("all");
  const [page,setPage]=useState(1);
  const [totalPages,setTotalPages]=useState(1);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState("");

  const load=useCallback(async(target=1)=>{
    setLoading(true);setError("");
    try{const response=await staffNotificationApi.list({page:target,page_size:20,unread_only:filter==="unread"});setItems(response.items);setUnread(response.unread_count);setPage(target);setTotalPages(response.total_pages);window.dispatchEvent(new CustomEvent<StaffNotificationUnreadEventDetail>(STAFF_NOTIFICATION_UNREAD_EVENT,{detail:{unread_count:response.unread_count}}));}catch(caught){setItems([]);setUnread(null);setError(supervisorApiErrorMessage(caught,"Unable to load notifications."));}finally{setLoading(false);}
  },[filter]);
  useEffect(()=>{void Promise.resolve().then(()=>load(1));},[load]);
  async function markRead(item:StaffNotification){if(item.is_read)return;try{await staffNotificationApi.markRead(item.id);await load(page);}catch(caught){setError(supervisorApiErrorMessage(caught,"Unable to mark notification as read."));}}
  async function markAll(){try{await staffNotificationApi.markAllRead();await load(1);}catch(caught){setError(supervisorApiErrorMessage(caught,"Unable to mark notifications as read."));}}

  return <main className="supervisor-page"><header className="supervisor-page-header"><div><div className="supervisor-eyebrow">COMMUNICATIONS</div><h1><span>Notifications</span></h1><p>Department-authorised operational updates.</p></div><div className="supervisor-header-actions"><button className="supervisor-button" onClick={()=>void load(page)} disabled={loading}><RefreshCw size={15}/>Refresh</button><button className="supervisor-button primary" onClick={()=>void markAll()} disabled={unread===null||unread===0}><CheckCheck size={15}/>Mark all read</button></div></header>
    {error&&<div className="supervisor-alert"><AlertTriangle size={18}/><span>{error}</span><button onClick={()=>setError("")}>Dismiss</button></div>}
    <section className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>{filter==="all"?"All notifications":"Unread notifications"}</h2><p>{unread === null ? "Unread count unavailable" : `${unread} unread`}</p></div><Bell size={19}/></div><div className="supervisor-toolbar"><button className={`supervisor-button ${filter==="all"?"primary":""}`} aria-pressed={filter==="all"} onClick={()=>setFilter("all")}>All</button><button className={`supervisor-button ${filter==="unread"?"primary":""}`} aria-pressed={filter==="unread"} onClick={()=>setFilter("unread")}>Unread</button></div>
      {loading?<div className="supervisor-loading-state">Loading notifications...</div>:error?<div className="supervisor-empty"><AlertTriangle size={24}/><h3>Notifications unavailable</h3><p>Retry to load your authorised inbox.</p></div>:items.length===0?<div className="supervisor-empty"><Bell size={24}/><h3>No notifications</h3><p>There are no notifications in this view.</p></div>:<div className="supervisor-notification-list">{items.map((item)=><article className={`supervisor-notification-item ${item.is_read?"":"unread"}`} key={item.id}><div className="supervisor-notification-icon"><Bell size={17}/></div><div><h3>{item.title}</h3><p>{item.message}</p>{item.grievance_reference&&<span className="supervisor-reference">{item.grievance_reference}</span>}</div><div><time>{new Date(item.created_at).toLocaleString("en-IN")}</time>{!item.is_read&&<button className="supervisor-button" style={{marginTop:"8px",display:"block"}} onClick={()=>void markRead(item)}>Mark read</button>}</div></article>)}</div>}
      {totalPages>1&&<div style={{padding:"12px 16px",display:"flex",justifyContent:"space-between"}}><button className="supervisor-button" disabled={page<=1} onClick={()=>void load(page-1)}>Previous</button><span>{page} / {totalPages}</span><button className="supervisor-button" disabled={page>=totalPages} onClick={()=>void load(page+1)}>Next</button></div>}
    </section></main>;
}
