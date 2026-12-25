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

    title = title.strip()
    description = description.strip()
    category_id = category_id.strip()
    taluka_name = taluka_name.strip()

    if not 5 <= len(title) <= 200:
        raise ValueError("Title must contain 5–200 characters.")

    if not 10 <= len(description) <= 5000:
        raise ValueError("Description must contain 10–5000 characters.")

    if not category_id or any(c.isspace() for c in category_id):
        raise ValueError("Select a valid category.")

    if not taluka_name:
        raise ValueError("Select a taluka.")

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

    return {
        "title": title,
        "description": description,
        "category_id": category_id,
        "taluka_name": taluka_name,
        "original_language": languages[language],
        "location_description": location_description,
    }
