import { useLanguage } from "../../i18n/LanguageContext";
import type { TranslationKey } from "../../i18n/translations";

export type GrievancePriority = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

type PriorityBadgeProps = {
  priority: GrievancePriority;
  className?: string;
};

const priorityConfig: Record<
  GrievancePriority,
  { key: TranslationKey; tone: "low" | "medium" | "high" | "critical" }
> = {
  LOW: { key: "priorityLow", tone: "low" },
  MEDIUM: { key: "priorityMedium", tone: "medium" },
  HIGH: { key: "priorityHigh", tone: "high" },
  CRITICAL: { key: "priorityCritical", tone: "critical" },
};

export default function PriorityBadge({
  priority,
  className = "",
}: PriorityBadgeProps) {
  const { t } = useLanguage();
  const config = priorityConfig[priority];

  return (
    <span
      className={`citizen-badge citizen-badge--priority-${config.tone} ${className}`.trim()}
    >
      {t(config.key)}
    </span>
  );
}
