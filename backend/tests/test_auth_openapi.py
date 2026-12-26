from fastapi.testclient import TestClient

from backend.app.main import app


def test_openapi_documents_http_bearer_and_auth_me_endpoint():
    client = TestClient(app)
    response = client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()

    security_schemes = spec.get("components", {}).get("securitySchemes", {})
    assert "HTTPBearer" in security_schemes
    assert security_schemes["HTTPBearer"]["type"] == "http"
    assert security_schemes["HTTPBearer"]["scheme"] == "bearer"

    auth_me = spec["paths"]["/api/v1/auth/me"]["get"]
    assert auth_me["operationId"] == "getCurrentUser"
    assert {"HTTPBearer": []} in auth_me.get("security", [])
    assert {"200", "401", "403", "503"}.issubset(auth_me["responses"].keys())

    # Public reference routes remain unauthenticated
    categories_get = spec["paths"]["/api/v1/categories"]["get"]
    assert "security" not in categories_get
