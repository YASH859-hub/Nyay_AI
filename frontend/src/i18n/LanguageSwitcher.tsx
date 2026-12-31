import { Languages } from "lucide-react";
import { useLanguage } from "./LanguageContext";
import type { Language } from "./translations";

export default function LanguageSwitcher() {
  const { language, setLanguage, t } = useLanguage();

  return (
    <label className="language-select">
      <Languages size={16} />
      <select
        aria-label={t("selectLanguage")}
        value={language}
        onChange={(e) => setLanguage(e.target.value as Language)}
      >
        <option value="en">English</option>
        <option value="hi">हिन्दी</option>
        <option value="mr">मराठी</option>
      </select>
    </label>
  );
}
