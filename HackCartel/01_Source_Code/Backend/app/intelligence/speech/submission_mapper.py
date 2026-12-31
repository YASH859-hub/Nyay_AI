from backend.app.schemas.grievance import GrievanceCreateRequest


def prepare_submission(
    *,
    title: str,
    description: str,
    category_id: str,
    taluka_name: str,
    language: str,
    citizen_confirmed: bool,
    location_description: str | None = None,
) -> dict:
    if citizen_confirmed is not True:
        raise ValueError("Citizen confirmation is required.")

    languages = {
        "mr-IN": "mr",
        "hi-IN": "hi",
        "en-IN": "en",
        "mr": "mr",
        "hi": "hi",
        "en": "en",
    }

    if language not in languages:
        raise ValueError("Unsupported language.")

    request = GrievanceCreateRequest.model_validate({
        "title": title,
        "description": description,
        "category_id": category_id,
        "taluka_name": taluka_name,
        "original_language": languages[language],
        "location_description": location_description,
    })

    return request.model_dump(mode="json")
