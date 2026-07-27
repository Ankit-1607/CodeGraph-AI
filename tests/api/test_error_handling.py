from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.main import create_app
from packages.core.exceptions import CodeGraphError, SymbolNotFoundError


def _app_with_failing_routes() -> FastAPI:
    app = create_app()

    @app.get("/_test/not-found")
    async def _not_found() -> None:
        raise SymbolNotFoundError("symbol abc not found")

    @app.get("/_test/domain")
    async def _domain() -> None:
        raise CodeGraphError("generic failure")

    return app


def test_not_found_maps_to_404() -> None:
    with TestClient(_app_with_failing_routes()) as client:
        response = client.get("/_test/not-found")
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "SYMBOL_NOT_FOUND", "message": "symbol abc not found"}}


def test_domain_error_maps_to_400() -> None:
    with TestClient(_app_with_failing_routes()) as client:
        response = client.get("/_test/domain")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "CODEGRAPH_ERROR"
