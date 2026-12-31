const SENTENCE_SPLIT_RE = /[.!?\u0964\n]+/;
const TRAILING_PUNCT_RE = /[\s,;:\-\u2013\u2014.!?\u0964]+$/;

/**
 * Derive a concise, editable grievance title from a voice transcript.
 * Supports Marathi, Hindi (including Devanagari danda `।`), and English.
 * Never fabricates complaint facts.
 */
export function deriveTitleFromTranscript(
  transcript: string,
  maxLength = 120,
): string {
  const normalized = transcript.replace(/\s+/g, " ").trim();
  if (!normalized || maxLength < 1) return "";

  const firstClause = normalized.split(SENTENCE_SPLIT_RE, 1)[0]?.trim() || normalized;
  let candidate = firstClause.replace(TRAILING_PUNCT_RE, "").trim();
  if (!candidate) return "";

  if (candidate.length > maxLength) {
    const budget = Math.max(1, maxLength - 3);
    let truncated = candidate.slice(0, budget);
    const lastSpace = truncated.lastIndexOf(" ");
    if (lastSpace > 0) {
      truncated = truncated.slice(0, lastSpace);
    }
    truncated = truncated.replace(TRAILING_PUNCT_RE, "").trim();
    candidate = truncated ? `${truncated}...` : candidate.slice(0, maxLength);
  }

  if (/^[a-z]/.test(candidate)) {
    candidate = candidate.charAt(0).toUpperCase() + candidate.slice(1);
  }
  return candidate;
}
