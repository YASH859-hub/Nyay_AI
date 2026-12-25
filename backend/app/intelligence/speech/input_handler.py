def prepare_input(
    *,
    text=None,
    audio=None,
    mime="audio/wav",
    locale="mr-IN",
    consent=False,
    api_key=None,
    client=None,
):
    """Prepare citizen input for the complaint understanding agent."""

    if text is not None and audio is not None:
        raise ValueError("Provide either text or audio.")

    if text is not None:
        cleaned = text.strip()

        if not cleaned:
            raise ValueError("Complaint text cannot be empty.")

        return {
            "source": "text",
            "complaint_text": cleaned,
            "language": locale,
            "needs_review": True,
            "fallback": None,
        }

    if audio is None:
        raise ValueError("Text or audio is required.")

    if client is None:
        raise ValueError("Speech client is required.")

    from .transcribe import draft_from_audio

    result = draft_from_audio(
        audio=audio,
        mime=mime,
        locale=locale,
        consent=consent,
        api_key=api_key,
        client=client,
    )

    return {
        "source": "voice",
        "complaint_text": result["transcript"],
        "language": result["language"],
        "needs_review": True,
        "fallback": result["fallback"],
    }
