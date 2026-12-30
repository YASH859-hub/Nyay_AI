import { useMemo } from "react";
import { Building2, Languages, ShieldCheck, UserRound } from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import "./supervisor-pages.css";

const languageNames:Record<string,string>={en:"English",hi:"Hindi",mr:"Marathi"};

export default function SupervisorProfile(){
  const {user,session}=useAuth();
  const name=user?.display_name?.trim()||"Department Supervisor";
  const initials=useMemo(()=>name.split(/\s+/).slice(0,2).map((part)=>part[0]?.toUpperCase()).join("")||"SP",[name]);
  const memberships=user?.department_memberships.filter((item)=>item.department_role==="SUPERVISOR")||[];

  return <main className="supervisor-page"><header className="supervisor-page-header"><div><div className="supervisor-eyebrow">ACCOUNT &amp; ACCESS</div><h1>My <span>Profile</span></h1><p>Verified professional identity and supervisor department access.</p></div><span className="supervisor-button"><ShieldCheck size={15}/>Secure account</span></header>
    <div className="supervisor-profile-grid"><section className="supervisor-panel supervisor-profile-card"><div className="supervisor-profile-avatar">{initials}</div><h2>{name}</h2><p>Department Supervisor</p><span className="supervisor-status status-resolved">{user?.is_active?"Active account":"Inactive account"}</span></section>
      <section className="supervisor-panel supervisor-profile-section"><div className="supervisor-panel-heading" style={{margin:"-16px -16px 16px",height:"64px"}}><div><h2>Professional information</h2><p>Values from the authenticated account</p></div></div><div className="supervisor-info-grid">
        <div className="supervisor-info-item"><span>Full name</span><strong>{name}</strong></div><div className="supervisor-info-item"><span>Platform role</span><strong>{user?.platform_role||"Unavailable"}</strong></div><div className="supervisor-info-item"><span><Languages size={13}/> Preferred language</span><strong>{languageNames[user?.preferred_language||"en"]||user?.preferred_language||"English"}</strong></div><div className="supervisor-info-item"><span><Building2 size={13}/> Authorised memberships</span><strong>{memberships.length}</strong></div><div className="supervisor-info-item"><span><UserRound size={13}/> Account session</span><strong>{session?"Active":"Unavailable"}</strong></div><div className="supervisor-info-item"><span><ShieldCheck size={13}/> Staff account status</span><strong>{user?.is_active?"Active":"Inactive"}</strong></div>
      </div></section>
    </div>
  </main>;
}
