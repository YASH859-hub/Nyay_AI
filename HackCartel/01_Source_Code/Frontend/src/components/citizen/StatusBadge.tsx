import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  FileCheck2,
  RefreshCw,
  Send,
  UserCheck,
} from "lucide-react";
import type { GrievanceStatus } from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";
import type { TranslationKey } from "../../i18n/translations";

type StatusBadgeProps = {
  status: GrievanceStatus;
  overdue?: boolean;
  className?: string;
};

const statusConfig: Record<
  GrievanceStatus,
  { key: TranslationKey; tone: "neutral" | "info" | "warning" | "success"; icon: typeof Send }
> = {
  SUBMITTED: { key: "statusSubmitted", tone: "neutral", icon: Send },
  ASSIGNED: { key: "statusAssigned", tone: "info", icon: UserCheck },
  IN_PROGRESS: { key: "statusInProgress", tone: "warning", icon: Clock3 },
  REOPENED: { key: "statusReopened", tone: "warning", icon: RefreshCw },
  RESOLVED: { key: "statusResolved", tone: "success", icon: CheckCircle2 },
  CLOSED: { key: "statusClosed", tone: "success", icon: FileCheck2 },
};

export default function StatusBadge({
  status,
  overdue = false,
  className = "",
}: StatusBadgeProps) {
  const { t } = useLanguage();
  const config = statusConfig[status];
  const Icon = overdue ? AlertTriangle : config.icon;
  const toneClass = overdue ? "error" : config.tone;

  return (
    <span className={`citizen-badge citizen-badge--${toneClass} ${className}`.trim()}>
      <Icon size={13} aria-hidden="true" />
      <span>{t(config.key)}</span>
      {overdue && <span className="citizen-badge__tag">· {t("overdue")}</span>}
    </span>
  );
}
