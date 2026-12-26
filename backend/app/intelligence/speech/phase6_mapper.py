def build_reviewed_intake_payload(
    *,
    reviewed_text: str,
    language: str,
    citizen_reviewed: bool,
) -> dict:
    """Map citizen-reviewed input to the Phase 6 intake contract."""

    if citizen_reviewed is not True:
        raise ValueError("Citizen review is required.")

    if not isinstance(reviewed_text, str):
        raise ValueError("Reviewed text must be a string.")

    text = reviewed_text.strip()

    if not 5 <= len(text) <= 5000:
        raise ValueError("Text must contain 5–5000 characters.")

    languages = {
        "mr-IN": "mr",
        "hi-IN": "hi",
        "en-IN": "en",
        "mr": "mr",
        "hi": "hi",
        "en": "en",
    }

    if not isinstance(language, str) or language not in languages:
        raise ValueError("Unsupported language.")

    return {
        "raw_text": text,
        "locale": languages[language],
    }
