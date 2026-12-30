import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowRight, CheckCircle2, CircleHelp, Clock3, FilePlus2,
  FolderOpen, LayoutDashboard, LogOut, MapPin, Search, ShieldCheck, Sparkles,
} from "lucide-react";
import { citizenApi } from "../../api/citizen";
import { signOut } from "../../api/supabase";
import CitizenUpdatesBell from "../../components/citizen/CitizenUpdatesBell";
import LanguageSwitcher from "../../i18n/LanguageSwitcher";
import { useLanguage } from "../../i18n/LanguageContext";

type Grievance = {
  grievance_id: string;
  tracking_number?: string;
  title?: string;
  category?: string;
  status?: string;
  submitted_at?: string;
  priority?: string;
};
type Profile = {
  display_name?: string | null;
  preferred_language?: "en" | "hi" | "mr";
  taluka_name?: string | null;
};

const copy = {
  en: {
    portal: "Citizen Grievance Portal", districtLine: "Nanded District · Civic Grievance Support", verified: "Verified Citizen",
    dashboard: "Dashboard", submit: "Submit Grievance", myGrievances: "My Grievances", help: "Help & Helpline",
    helpline: "Civic Helpline: 1905 (24/7 Toll-Free)", welcome: "Namaste", welcomeText: "A simpler way to raise a concern and stay informed about its progress.",
    submitNew: "Submit New Grievance", track: "Track a Grievance", total: "Total Grievances", pending: "Pending", progress: "In Progress", resolved: "Resolved",
    allTime: "All submissions", awaiting: "Awaiting review", withDepartment: "Being handled", closed: "Resolved or closed", recent: "Recent Grievances", viewAll: "View all",
    reference: "Reference ID", grievance: "Grievance", date: "Submitted", status: "Status", action: "Action", details: "View details",
    loading: "Loading your dashboard…", loadError: "We couldn’t load your dashboard. Check your connection and try again.", emptyTitle: "Your grievance space is ready",
    emptyText: "Once you submit a grievance, its reference and progress will appear here.", first: "Submit your first grievance", latest: "Latest grievance",
    noLatest: "Your latest submission will appear here.", assistance: "Nyay Saathi AI Sahayak", assistanceText: "Need help putting your concern into words? Start a grievance in your preferred language.",
    start: "Start a grievance", footer: "Nyay Saathi · Citizen Grievance Support", accessibility: "Accessibility", charter: "Citizen Charter", privacy: "Privacy Policy",
    signOut: "Sign out", search: "Search by reference, title or category…", noResults: "No matching grievances found.", district: "Nanded District", retry: "Try again", refreshing: "Refreshing…", refresh: "Refresh",
    greetingFallback: "Citizen", pendingHint: "Submitted or assigned", profile: "Citizen account",
  },
  hi: {
    portal: "नागरिक शिकायत पोर्टल", districtLine: "नांदेड़ जिला · नागरिक शिकायत सहायता", verified: "सत्यापित नागरिक",
    dashboard: "डैशबोर्ड", submit: "शिकायत दर्ज करें", myGrievances: "मेरी शिकायतें", help: "सहायता और हेल्पलाइन",
    helpline: "नागरिक हेल्पलाइन: 1905 (24/7 टोल-फ्री)", welcome: "नमस्ते", welcomeText: "शिकायत दर्ज करने और उसकी प्रगति की जानकारी पाने का आसान तरीका।",
    submitNew: "नई शिकायत दर्ज करें", track: "शिकायत ट्रैक करें", total: "कुल शिकायतें", pending: "लंबित", progress: "प्रगति पर", resolved: "समाधान हुआ",
    allTime: "कुल दर्ज शिकायतें", awaiting: "समीक्षा की प्रतीक्षा", withDepartment: "कार्रवाई जारी", closed: "समाधान या बंद", recent: "हाल की शिकायतें", viewAll: "सभी देखें",
    reference: "संदर्भ आईडी", grievance: "शिकायत", date: "दर्ज की गई", status: "स्थिति", action: "कार्रवाई", details: "विवरण देखें",
    loading: "डैशबोर्ड लोड हो रहा है…", loadError: "डैशबोर्ड लोड नहीं हो सका। कनेक्शन जांचें और फिर कोशिश करें।", emptyTitle: "आपका शिकायत डैशबोर्ड तैयार है",
    emptyText: "शिकायत दर्ज करने के बाद उसका संदर्भ और प्रगति यहां दिखाई देगी।", first: "पहली शिकायत दर्ज करें", latest: "नवीनतम शिकायत",
    noLatest: "आपकी नवीनतम शिकायत यहां दिखाई देगी।", assistance: "न्याय साथी AI सहायक", assistanceText: "अपनी समस्या बताने में मदद चाहिए? अपनी पसंदीदा भाषा में शिकायत शुरू करें।",
    start: "शिकायत शुरू करें", footer: "न्याय साथी · नागरिक शिकायत सहायता", accessibility: "सुगम्यता", charter: "नागरिक चार्टर", privacy: "गोपनीयता नीति",
    signOut: "लॉग आउट", search: "संदर्भ, शीर्षक या श्रेणी खोजें…", noResults: "कोई मिलती-जुलती शिकायत नहीं मिली।", district: "नांदेड़ जिला", retry: "फिर कोशिश करें", refreshing: "रीफ्रेश हो रहा है…", refresh: "रीफ्रेश",
    greetingFallback: "नागरिक", pendingHint: "दर्ज या आवंटित", profile: "नागरिक खाता",
  },
  mr: {
    portal: "नागरिक तक्रार पोर्टल", districtLine: "नांदेड जिल्हा · नागरी तक्रार सहाय्य", verified: "सत्यापित नागरिक",
    dashboard: "डॅशबोर्ड", submit: "तक्रार नोंदवा", myGrievances: "माझ्या तक्रारी", help: "मदत आणि हेल्पलाइन",
    helpline: "नागरी हेल्पलाइन: 1905 (24/7 टोल-फ्री)", welcome: "नमस्कार", welcomeText: "तक्रार नोंदवण्याचा आणि तिच्या प्रगतीची माहिती मिळवण्याचा सोपा मार्ग.",
    submitNew: "नवीन तक्रार नोंदवा", track: "तक्रारीचा मागोवा घ्या", total: "एकूण तक्रारी", pending: "प्रलंबित", progress: "प्रगतीपथावर", resolved: "निकाली",
    allTime: "एकूण नोंदवलेल्या", awaiting: "पुनरावलोकनाच्या प्रतीक्षेत", withDepartment: "कार्यवाही सुरू", closed: "निकाली किंवा बंद", recent: "अलीकडील तक्रारी", viewAll: "सर्व पहा",
    reference: "संदर्भ आयडी", grievance: "तक्रार", date: "नोंदवली", status: "स्थिती", action: "कृती", details: "तपशील पहा",
    loading: "डॅशबोर्ड लोड होत आहे…", loadError: "डॅशबोर्ड लोड झाला नाही. कनेक्शन तपासून पुन्हा प्रयत्न करा.", emptyTitle: "तुमचा तक्रार डॅशबोर्ड तयार आहे",
    emptyText: "तक्रार नोंदवल्यानंतर तिचा संदर्भ आणि प्रगती येथे दिसेल.", first: "पहिली तक्रार नोंदवा", latest: "नवीनतम तक्रार",
    noLatest: "तुमची नवीनतम तक्रार येथे दिसेल.", assistance: "न्याय साथी AI सहाय्यक", assistanceText: "समस्या मांडण्यासाठी मदत हवी आहे? आपल्या पसंतीच्या भाषेत तक्रार सुरू करा.",
    start: "तक्रार सुरू करा", footer: "न्याय साथी · नागरिक तक्रार सहाय्य", accessibility: "सुलभता", charter: "नागरिक सनद", privacy: "गोपनीयता धोरण",
    signOut: "बाहेर पडा", search: "संदर्भ, शीर्षक किंवा वर्ग शोधा…", noResults: "जुळणारी तक्रार आढळली नाही.", district: "नांदेड जिल्हा", retry: "पुन्हा प्रयत्न करा", refreshing: "रीफ्रेश होत आहे…", refresh: "रीफ्रेश",
    greetingFallback: "नागरिक", pendingHint: "नोंदवलेली किंवा नियुक्त", profile: "नागरिक खाते",
  },
} as const;

const statusLabels: Record<string, { en: string; hi: string; mr: string }> = {
  SUBMITTED: { en: "Submitted", hi: "दर्ज की गई", mr: "नोंदवली" },
  ASSIGNED: { en: "Assigned", hi: "सौंपी गई", mr: "नियुक्त" },
  IN_PROGRESS: { en: "In progress", hi: "प्रगति पर", mr: "प्रगतीपथावर" },
  REOPENED: { en: "Reopened", hi: "फिर से खोली गई", mr: "पुन्हा उघडली" },
  RESOLVED: { en: "Resolved", hi: "समाधान हुआ", mr: "निकाली" },
  CLOSED: { en: "Closed", hi: "बंद", mr: "बंद" },
};

function normalizeGrievances(data: unknown): Grievance[] {
  if (Array.isArray(data)) return data as Grievance[];
  if (data && typeof data === "object") {
    const value = data as { items?: unknown; grievances?: unknown; results?: unknown };
    if (Array.isArray(value.items)) return value.items as Grievance[];
    if (Array.isArray(value.grievances)) return value.grievances as Grievance[];
    if (Array.isArray(value.results)) return value.results as Grievance[];
  }
  return [];
}

function romanNameToDevanagari(value: string) {
  // Display-only phonetic transliteration; the saved profile name is untouched.
  const consonants: Record<string, string> = {
    kh: "ख", gh: "घ", chh: "छ", ch: "च", jh: "झ", j: "ज", th: "थ", dh: "ध", ph: "फ", bh: "भ", sh: "श", ng: "ङ", ny: "ञ",
    k: "क", g: "ग", c: "क", t: "त", d: "द", n: "न", p: "प", b: "ब", m: "म", y: "य", r: "र", l: "ल", v: "व", w: "व", s: "स", h: "ह", f: "फ़", z: "ज़", q: "क", x: "क्स",
  };
  const vowels: Record<string, { independent: string; sign: string }> = {
    aa: { independent: "आ", sign: "ा" }, a: { independent: "अ", sign: "" }, ee: { independent: "ई", sign: "ी" }, ii: { independent: "ई", sign: "ी" }, i: { independent: "इ", sign: "ि" },
    oo: { independent: "ऊ", sign: "ू" }, uu: { independent: "ऊ", sign: "ू" }, u: { independent: "उ", sign: "ु" }, ai: { independent: "ऐ", sign: "ै" }, ay: { independent: "ए", sign: "े" }, ei: { independent: "ए", sign: "े" },
    au: { independent: "औ", sign: "ौ" }, ou: { independent: "औ", sign: "ौ" }, o: { independent: "ओ", sign: "ो" }, e: { independent: "ए", sign: "े" },
  };
  const input = value.toLocaleLowerCase();
  return input.split(/([\s'-]+)/).map((word) => {
    if (!word || /^[\s'-]+$/.test(word)) return word;
    let out = "";
    let i = 0;
    let pendingConsonant = false;
    while (i < word.length) {
      const tri = word.slice(i, i + 3);
      const pair = word.slice(i, i + 2);
      const vowel = vowels[tri] || vowels[pair] || vowels[word[i]];
      if (vowel) {
        out += pendingConsonant ? vowel.sign : vowel.independent;
        pendingConsonant = false;
        i += vowels[tri] ? 3 : vowels[pair] ? 2 : 1;
        continue;
      }
      const key = consonants[pair] ? pair : word[i];
      const mapped = consonants[key];
      if (mapped) {
        if (pendingConsonant) out += "्";
        out += mapped;
        pendingConsonant = true;
        i += key.length;
      } else {
        out += word[i];
        pendingConsonant = false;
        i++;
      }
    }
    return out;
  }).join("");
}

function localizedDisplayName(name: string | null | undefined, language: "en" | "hi" | "mr") {
  const value = name?.trim();
  if (!value) return copy[language].greetingFallback;
  if (language === "en" || /[\u0900-\u097f]/.test(value)) return value;
  return romanNameToDevanagari(value);
}

export default function CitizenDashboard() {
  const navigate = useNavigate();
  const { language } = useLanguage();
  const t = copy[language];
  const [profile, setProfile] = useState<Profile | null>(null);
  const displayName = localizedDisplayName(profile?.display_name, language);
  const [grievances, setGrievances] = useState<Grievance[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [profileResult, grievanceResult] = await Promise.allSettled([
        citizenApi.getProfile(),
        citizenApi.getMyGrievances(),
      ]);
      if (profileResult.status === "fulfilled") setProfile(profileResult.value.data as Profile);
      if (grievanceResult.status === "fulfilled") setGrievances(normalizeGrievances(grievanceResult.value.data));
      if (profileResult.status === "rejected" && grievanceResult.status === "rejected") throw new Error("dashboard-load-failed");
      if (grievanceResult.status === "rejected") throw new Error("grievances-load-failed");
    } catch {
      setError(t.loadError);
    } finally {
      setLoading(false);
    }
  }, [t.loadError]);

  useEffect(() => { void Promise.resolve().then(loadDashboard); }, [loadDashboard]);

  const sortedGrievances = useMemo(() => [...grievances].sort((a, b) => {
    const aTime = a.submitted_at ? new Date(a.submitted_at).getTime() : 0;
    const bTime = b.submitted_at ? new Date(b.submitted_at).getTime() : 0;
    return bTime - aTime;
  }), [grievances]);

  const counts = useMemo(() => ({
    total: grievances.length,
    pending: grievances.filter(g => ["SUBMITTED", "ASSIGNED"].includes(g.status ?? "")).length,
    progress: grievances.filter(g => ["IN_PROGRESS", "REOPENED"].includes(g.status ?? "")).length,
    resolved: grievances.filter(g => ["RESOLVED", "CLOSED"].includes(g.status ?? "")).length,
  }), [grievances]);

  const filtered = useMemo(() => {
    const q = query.trim().toLocaleLowerCase();
    return sortedGrievances.filter(g => !q || [g.tracking_number, g.title, g.category, g.status].some(v => v?.toLocaleLowerCase().includes(q))).slice(0, 5);
  }, [sortedGrievances, query]);

  const latest = sortedGrievances[0];
  const statusText = (status?: string) => statusLabels[status ?? ""]?.[language] ?? (status || "—").replaceAll("_", " ");
  const statusClass = (status?: string) => {
    if (["RESOLVED", "CLOSED"].includes(status ?? "")) return "ns-status ns-status-success";
    if (["SUBMITTED", "ASSIGNED"].includes(status ?? "")) return "ns-status ns-status-warning";
    if (["IN_PROGRESS", "REOPENED"].includes(status ?? "")) return "ns-status ns-status-info";
    return "ns-status";
  };
  const dateText = (value?: string) => {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return new Intl.DateTimeFormat(language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN", { day: "2-digit", month: "short", year: "numeric" }).format(date);
  };

  async function logout() {
    try { await signOut(); } finally { navigate("/login/citizen", { replace: true }); }
  }

  const stats = [
    { label: t.total, value: counts.total, foot: t.allTime, icon: <FolderOpen size={20} />, tone: "blue" },
    { label: t.pending, value: counts.pending, foot: t.awaiting, icon: <Clock3 size={20} />, tone: "amber" },
    { label: t.progress, value: counts.progress, foot: t.withDepartment, icon: <LayoutDashboard size={20} />, tone: "violet" },
    { label: t.resolved, value: counts.resolved, foot: t.closed, icon: <CheckCircle2 size={20} />, tone: "green" },
  ];

  return (
    <div className="ns-dashboard">
      <style>{`
        .ns-dashboard{--navy:#102747;--blue:#123b9a;--teal:#087f78;--ink:#172b45;--muted:#64748b;--line:#dbe3ed;--surface:#fff;min-height:100vh;display:flex;flex-direction:column;background:#f4f7fb;color:var(--ink);font-family:inherit}
        .ns-dashboard *{box-sizing:border-box}.ns-tricolor{height:4px;display:grid;grid-template-columns:1fr 1fr 1fr;flex:none}.ns-tricolor span:nth-child(1){background:#ff9933}.ns-tricolor span:nth-child(2){background:#fff}.ns-tricolor span:nth-child(3){background:#138808}
        .ns-shell{width:min(1440px,100%);margin:0 auto;padding-left:clamp(16px,3vw,42px);padding-right:clamp(16px,3vw,42px)}.ns-header{background:#fff;border-bottom:1px solid var(--line)}
        .ns-head-inner{min-height:86px;display:flex;align-items:center;justify-content:space-between;gap:22px;padding-top:13px;padding-bottom:13px}.ns-brand{display:flex;align-items:center;gap:13px;min-width:260px}.ns-brand-icon{width:48px;height:48px;border-radius:12px;background:var(--navy);color:white;display:grid;place-items:center;box-shadow:0 5px 12px #10274722}
        .ns-brand-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.ns-brand-name{font-size:21px;line-height:1.1;font-weight:800;letter-spacing:-.45px;color:var(--navy)}.ns-pill{font-size:10px;font-weight:700;padding:5px 8px;border-radius:5px;background:#eff4ff;color:#21458e;border:1px solid #d8e2f4}.ns-pill-teal{background:#087f78;color:#fff;border-color:#087f78}.ns-brand-sub{font-size:11px;color:var(--muted);margin-top:5px}
        .ns-head-tools{display:flex;align-items:center;gap:12px}.ns-location{display:flex;align-items:center;gap:7px;padding:9px 13px;border:1px solid var(--line);border-radius:30px;background:#f8fafc;color:#42546b;font-size:11px;white-space:nowrap}.ns-notice{width:39px;height:39px;border:1px solid var(--line);border-radius:9px;background:#f8fafc;color:var(--navy);display:grid;place-items:center}
        .ns-user{display:flex;align-items:center;gap:10px;padding:4px 8px 4px 13px;border-left:1px solid var(--line);min-width:155px;text-decoration:none;color:inherit;border-radius:8px;transition:background .15s}.ns-user:hover{background:#f1f5f9}.ns-notice:hover{background:#eef4ff;border-color:#bfd4f5}.ns-avatar{width:39px;height:39px;border-radius:50%;background:#103b9c;color:white;display:grid;place-items:center;font-size:14px;font-weight:800}.ns-user-name{font-size:12px;font-weight:750;color:#182b43;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ns-user-meta{font-size:10px;color:var(--muted);margin-top:3px}
        .ns-nav{background:var(--navy);color:white;box-shadow:0 3px 10px #10274718}.ns-nav-inner{min-height:51px;display:flex;align-items:center;justify-content:space-between;gap:15px}.ns-nav-links{display:flex;align-items:stretch;gap:3px;min-height:51px}.ns-nav-link{display:flex;align-items:center;gap:8px;padding:0 15px;color:#dce6f5;text-decoration:none;font-size:12px;font-weight:650;border-bottom:3px solid transparent;transition:background .18s,color .18s}.ns-nav-link:hover,.ns-nav-link.active{background:#1c3d70;color:#fff}.ns-nav-link.active{border-bottom-color:#ff9933}.ns-helpline{display:flex;align-items:center;gap:7px;color:#dce6f5;font-size:10px;white-space:nowrap}
        .ns-content{flex:1;padding-top:27px;padding-bottom:34px;display:flex;flex-direction:column;gap:21px}.ns-hero{position:relative;overflow:hidden;background:linear-gradient(110deg,#fff 0%,#fff 67%,#f1f6ff 100%);border:1px solid var(--line);border-radius:13px;padding:27px 29px;display:flex;align-items:center;justify-content:space-between;gap:22px;box-shadow:0 5px 18px #10274708}.ns-hero:after{content:"";position:absolute;right:-55px;top:-90px;width:230px;height:230px;border:1px solid #dce7f7;border-radius:50%;box-shadow:0 0 0 24px #dce7f733,0 0 0 48px #dce7f722;pointer-events:none}.ns-hero-copy,.ns-actions{position:relative;z-index:1}.ns-kicker{display:flex;align-items:center;gap:7px;color:var(--teal);font-size:11px;font-weight:750;margin-bottom:10px}.ns-hero h1{font-size:clamp(24px,2.5vw,32px);line-height:1.18;color:var(--navy);margin:0 0 9px;font-weight:800;letter-spacing:-.7px}.ns-hero p{margin:0;color:#53657b;font-size:13px;line-height:1.65;max-width:620px}.ns-actions{display:flex;gap:9px;flex-wrap:wrap}.ns-btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:10px 16px;border-radius:8px;font-size:12px;font-weight:750;text-decoration:none;border:1px solid transparent;cursor:pointer;transition:transform .16s,box-shadow .16s,background .16s}.ns-btn:hover{transform:translateY(-1px);box-shadow:0 5px 12px #10274718}.ns-btn-primary{background:#103b9c;color:#fff}.ns-btn-primary:hover{background:#0b2f83}.ns-btn-secondary{background:#fff;color:var(--navy);border-color:#cbd7e6}
        .ns-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.ns-stat{position:relative;background:#fff;border:1px solid var(--line);border-radius:11px;padding:17px 18px 16px;box-shadow:0 3px 12px #10274708;overflow:hidden}.ns-stat:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--tone)}.ns-stat-top{display:flex;align-items:center;justify-content:space-between;gap:8px;color:#53657b;font-size:12px;font-weight:700}.ns-stat-icon{width:37px;height:37px;border-radius:10px;display:grid;place-items:center;background:var(--tint);color:var(--tone)}.ns-stat-number{font-size:29px;font-weight:800;color:var(--navy);margin-top:12px;line-height:1}.ns-stat-foot{font-size:10px;color:#8290a2;margin-top:7px}.ns-tone-blue{--tone:#1746a2;--tint:#edf3ff}.ns-tone-amber{--tone:#b45309;--tint:#fff6e8}.ns-tone-violet{--tone:#6551b5;--tint:#f2efff}.ns-tone-green{--tone:#15803d;--tint:#eaf8ef}
        .ns-columns{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(290px,.95fr);gap:19px;align-items:start}.ns-section-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}.ns-section-head h2{font-size:18px;color:var(--navy);margin:0;font-weight:800;letter-spacing:-.25px}.ns-section-sub{font-size:10px;color:#8491a2;margin-top:4px}.ns-view-all{display:inline-flex;align-items:center;gap:6px;color:#1746a2;text-decoration:none;font-size:11px;font-weight:750;white-space:nowrap}.ns-table-card,.ns-latest-card{background:#fff;border:1px solid var(--line);border-radius:11px;overflow:hidden;box-shadow:0 3px 12px #10274708}.ns-table-toolbar{padding:12px 14px;border-bottom:1px solid #edf1f6;display:flex;justify-content:space-between;align-items:center;gap:12px}.ns-table-caption{font-size:10px;color:#8390a1}.ns-search{display:flex;align-items:center;gap:8px;border:1px solid #d6dfeb;border-radius:8px;padding:8px 10px;color:#7a899c;background:#fff}.ns-search:focus-within{border-color:#7293d2;box-shadow:0 0 0 3px #1746a20e}.ns-search input{border:0;outline:0;width:205px;max-width:35vw;font:inherit;font-size:11px;color:var(--ink);background:transparent}.ns-table-wrap{overflow-x:auto}.ns-table{width:100%;border-collapse:collapse;text-align:left;min-width:570px}.ns-table thead{background:#f7f9fc}.ns-table th{padding:12px 14px;font-size:9px;letter-spacing:.06em;text-transform:uppercase;color:#718096;border-bottom:1px solid var(--line);white-space:nowrap}.ns-table td{padding:14px;font-size:11px;color:#42546b;border-bottom:1px solid #edf1f6;vertical-align:middle}.ns-table tbody tr:last-child td{border-bottom:0}.ns-table tbody tr:hover{background:#fafcff}.ns-ref{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:#1746a2;font-size:10px;font-weight:750;white-space:nowrap}.ns-title{font-weight:750;color:#1b2d45;max-width:230px;white-space:normal;line-height:1.45}.ns-category{font-size:10px;color:#8a97a7;margin-top:3px}.ns-status{display:inline-flex;align-items:center;padding:5px 9px;border-radius:30px;font-size:9px;font-weight:800;background:#eef2f7;color:#526174;white-space:nowrap}.ns-status-success{background:#e8f7ed;color:#18713a}.ns-status-warning{background:#fff4df;color:#96530b}.ns-status-info{background:#eaf1ff;color:#244da3}.ns-detail-link{display:inline-flex;align-items:center;gap:4px;color:#1746a2;text-decoration:none;font-size:10px;font-weight:750;white-space:nowrap}.ns-empty{padding:38px 18px;text-align:center;color:#7d8b9e}.ns-empty-icon{width:54px;height:54px;margin:0 auto 13px;border-radius:16px;background:#f0f4fb;color:#637b9c;display:grid;place-items:center}.ns-empty h3{color:var(--navy);font-size:15px;margin:0 0 6px}.ns-empty p{font-size:11px;line-height:1.6;margin:0 auto 16px;max-width:340px}
        .ns-side{display:flex;flex-direction:column;gap:15px}.ns-latest-card{padding:17px}.ns-latest-top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:13px}.ns-card-heading{font-size:13px;color:var(--navy);font-weight:800}.ns-latest-empty{display:flex;align-items:flex-start;gap:11px;color:#8491a2}.ns-latest-empty-icon{width:37px;height:37px;border-radius:10px;background:#f0f4fb;color:#5d7596;display:grid;place-items:center;flex:none}.ns-latest-title{font-size:14px;color:var(--navy);font-weight:800;line-height:1.45;margin:8px 0}.ns-latest-meta{font-size:10px;color:#77869a;line-height:1.8}.ns-latest-track{margin-top:13px;padding-top:12px;border-top:1px solid #edf1f6;display:flex;justify-content:space-between;gap:8px;align-items:center}.ns-ai-card{position:relative;overflow:hidden;background:linear-gradient(135deg,#102747 0%,#153967 100%);color:#fff;border:1px solid #214b7d;border-radius:11px;padding:19px;display:flex;flex-direction:column;gap:12px;box-shadow:0 7px 18px #1027471a}.ns-ai-card:after{content:"";position:absolute;width:150px;height:150px;right:-75px;bottom:-85px;border:1px solid #ffffff20;border-radius:50%;box-shadow:0 0 0 18px #ffffff08}.ns-ai-head,.ns-ai-card p,.ns-ai-card .ns-btn{position:relative;z-index:1}.ns-ai-head{display:flex;align-items:center;gap:10px}.ns-ai-icon{width:39px;height:39px;border-radius:10px;background:#0b817b;display:grid;place-items:center}.ns-ai-card h2{font-size:14px;margin:0;font-weight:800}.ns-ai-tag{color:#a9c4ee;font-size:9px;margin-top:3px}.ns-ai-card p{font-size:11px;line-height:1.65;color:#d7e3f3;margin:0}.ns-ai-card .ns-btn{align-self:flex-start;background:#ff9933;color:#172b45}.ns-footer{background:#fff;border-top:1px solid var(--line)}.ns-footer-inner{min-height:56px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-top:12px;padding-bottom:12px;color:#8390a1;font-size:9px}.ns-footer-links{display:flex;gap:17px;flex-wrap:wrap}.ns-footer a{color:#607086;text-decoration:none}.ns-footer a:hover{text-decoration:underline}.ns-error{background:#fff1f1;color:#9b2525;border:1px solid #f2caca;padding:12px 14px;border-radius:8px;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:12px}.ns-retry{border:0;background:transparent;color:#9b2525;font:inherit;font-weight:750;text-decoration:underline;cursor:pointer;white-space:nowrap}.ns-loading{padding:36px 18px;text-align:center;color:#718096;font-size:12px}
        @media(max-width:1050px){.ns-columns{grid-template-columns:1fr}.ns-side{display:grid;grid-template-columns:1fr 1fr}.ns-helpline{display:none}}
        @media(max-width:760px){.ns-head-inner{align-items:flex-start;flex-wrap:wrap}.ns-head-tools{width:100%;justify-content:space-between;gap:8px}.ns-location{display:none}.ns-nav-inner{padding-top:0;padding-bottom:0}.ns-nav-links{width:100%;overflow-x:auto;min-height:48px}.ns-nav-link{white-space:nowrap;padding:0 12px;font-size:10px}.ns-stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.ns-stat{padding:14px}.ns-stat-number{font-size:25px}.ns-hero{padding:20px;align-items:flex-start}.ns-content{padding-top:18px}.ns-side{grid-template-columns:1fr}.ns-user{margin-left:auto;min-width:0}.ns-user-name{max-width:130px}.ns-footer-inner{align-items:flex-start}.ns-table-toolbar{align-items:flex-start;flex-direction:column}.ns-search{width:100%}.ns-search input{width:100%;max-width:none}}
        @media(max-width:430px){.ns-brand-name{font-size:19px}.ns-brand{min-width:0}.ns-pill{display:none}.ns-actions{width:100%}.ns-actions .ns-btn{flex:1;padding:10px 9px;font-size:10px}.ns-user-meta{display:none}.ns-avatar{width:34px;height:34px}.ns-notice{width:35px;height:35px}.ns-ai-card .ns-btn{width:100%}.ns-footer-links{gap:11px}}
        @media(prefers-reduced-motion:reduce){.ns-dashboard *{scroll-behavior:auto!important;transition:none!important}}
      `}</style>

      <div className="ns-tricolor" aria-hidden="true"><span /><span /><span /></div>
      <header className="ns-header">
        <div className="ns-shell ns-head-inner">
          <div className="ns-brand"><div className="ns-brand-icon"><ShieldCheck size={26} /></div><div><div className="ns-brand-row"><span className="ns-brand-name">Nyay Saathi</span><span className="ns-pill">{t.portal}</span></div><div className="ns-brand-sub">{t.districtLine}</div></div></div>
          <div className="ns-head-tools"><div className="ns-location"><MapPin size={14} />{t.district}{profile?.taluka_name ? ` · ${profile.taluka_name}` : ""}</div><LanguageSwitcher /><CitizenUpdatesBell buttonClassName="ns-notice" grievances={sortedGrievances} /><Link to="/citizen/profile" className="ns-user" title="My Profile"><div className="ns-avatar">{displayName.trim().charAt(0).toLocaleUpperCase()}</div><div><div className="ns-user-name">{displayName}</div><div className="ns-user-meta">{profile?.taluka_name || t.district} · {t.verified}</div></div></Link></div>
        </div>
        <nav className="ns-nav" aria-label="Primary portal navigation"><div className="ns-shell ns-nav-inner"><div className="ns-nav-links"><Link className="ns-nav-link active" to="/citizen/dashboard" aria-current="page"><LayoutDashboard size={16} />{t.dashboard}</Link><Link className="ns-nav-link" to="/citizen/submit"><FilePlus2 size={16} />{t.submit}</Link><Link className="ns-nav-link" to="/citizen/grievances"><FolderOpen size={16} />{t.myGrievances}</Link><Link className="ns-nav-link" to="/citizen/track"><Search size={16} />{t.track}</Link><button className="ns-nav-link" type="button" onClick={logout} style={{ background: "transparent", border: 0, cursor: "pointer" }}><LogOut size={16} />{t.signOut}</button></div><div className="ns-helpline"><CircleHelp size={14} />{t.helpline}</div></div></nav>
      </header>

      <main className="ns-shell ns-content">
        <section className="ns-hero"><div className="ns-hero-copy"><div className="ns-kicker"><CheckCircle2 size={15} />{t.portal} · {profile?.taluka_name || t.district}</div><h1>{t.welcome}, {displayName}</h1><p>{t.welcomeText}</p></div><div className="ns-actions"><Link to="/citizen/submit" className="ns-btn ns-btn-primary"><FilePlus2 size={16} />{t.submitNew}</Link><Link to="/citizen/track" className="ns-btn ns-btn-secondary"><Search size={16} />{t.track}</Link></div></section>

        {error && <div className="ns-error" role="alert"><span>{error}</span><button type="button" className="ns-retry" onClick={() => void loadDashboard()}>{t.retry}</button></div>}

        <section className="ns-stats" aria-label="Grievance statistics">{stats.map((item) => <article className={`ns-stat ns-tone-${item.tone}`} key={item.label}><div className="ns-stat-top"><span>{item.label}</span><span className="ns-stat-icon">{item.icon}</span></div><div className="ns-stat-number" aria-live="polite">{loading ? "—" : item.value}</div><div className="ns-stat-foot">{item.foot}</div></article>)}</section>

        <div className="ns-columns">
          <section id="recent-grievances"><div className="ns-section-head"><div><h2>{t.recent}</h2><div className="ns-section-sub">{counts.total} {t.total.toLocaleLowerCase()}</div></div><a className="ns-view-all" href="#recent-grievances">{t.viewAll} <ArrowRight size={14} /></a></div>
            <div className="ns-table-card">
              {loading ? <div className="ns-loading" aria-live="polite">{t.loading}</div> : grievances.length === 0 ? <div className="ns-empty"><div className="ns-empty-icon"><FolderOpen size={26} /></div><h3>{t.emptyTitle}</h3><p>{t.emptyText}</p><Link to="/citizen/submit" className="ns-btn ns-btn-primary">{t.first}</Link></div> : <>
                <div className="ns-table-toolbar"><span className="ns-table-caption">{t.viewAll}: {counts.total}</span><label className="ns-search"><Search size={14} /><input aria-label={t.search} value={query} onChange={e => setQuery(e.target.value)} placeholder={t.search} /></label></div>
                {filtered.length === 0 ? <div className="ns-empty">{t.noResults}</div> : <div className="ns-table-wrap"><table className="ns-table"><thead><tr><th>{t.reference}</th><th>{t.grievance}</th><th>{t.date}</th><th>{t.status}</th><th>{t.action}</th></tr></thead><tbody>{filtered.map(g => <tr key={g.grievance_id}><td><span className="ns-ref">{g.tracking_number || "—"}</span></td><td><div className="ns-title">{g.title || "—"}</div><div className="ns-category">{g.category || "—"}</div></td><td style={{ whiteSpace: "nowrap" }}>{dateText(g.submitted_at)}</td><td><span className={statusClass(g.status)}>{statusText(g.status)}</span></td><td><Link className="ns-detail-link" to={`/citizen/grievance/${g.grievance_id}`}>{t.details} <ArrowRight size={12} /></Link></td></tr>)}</tbody></table></div>}
              </>}
            </div>
          </section>

          <aside className="ns-side">
            <article className="ns-latest-card"><div className="ns-latest-top"><strong className="ns-card-heading">{t.latest}</strong>{latest && <span className={statusClass(latest.status)}>{statusText(latest.status)}</span>}</div>
              {latest ? <><div className="ns-ref">{latest.tracking_number || "—"}</div><h3 className="ns-latest-title">{latest.title || "—"}</h3><div className="ns-latest-meta">{latest.category || "—"}<br />{t.date}: {dateText(latest.submitted_at)}</div><div className="ns-latest-track"><span className="ns-table-caption">{latest.tracking_number || "—"}</span><Link to={`/citizen/grievance/${latest.grievance_id}`} className="ns-view-all">{t.details} <ArrowRight size={13} /></Link></div></> : <div className="ns-latest-empty"><span className="ns-latest-empty-icon"><FolderOpen size={18} /></span><span style={{ fontSize: 11, lineHeight: 1.6 }}>{t.noLatest}</span></div>}
            </article>
            <article className="ns-ai-card"><div className="ns-ai-head"><div className="ns-ai-icon"><Sparkles size={20} /></div><div><h2>{t.assistance}</h2><div className="ns-ai-tag">{t.portal}</div></div></div><p>{t.assistanceText}</p><Link to="/citizen/submit" className="ns-btn"><FilePlus2 size={15} />{t.start}</Link></article>
          </aside>
        </div>
      </main>
      <footer className="ns-footer"><div className="ns-shell ns-footer-inner"><span>{t.footer}</span><div className="ns-footer-links"><a href="#accessibility">{t.accessibility}</a><a href="#charter">{t.charter}</a><a href="#privacy">{t.privacy}</a></div></div></footer>
    </div>
  );
}
