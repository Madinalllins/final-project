"""Реализация и openapi.yaml описывают одни и те же операции."""

from __future__ import annotations

from pathlib import Path

import yaml

from app.core.config import Settings
from app.main import create_app

CONTRACT = Path(__file__).resolve().parents[2] / "openapi.yaml"
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def contract_operations() -> dict[tuple[str, str], str]:
    spec = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return {
        (method.upper(), path): operation["operationId"]
        for path, item in spec["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def app_operations() -> dict[tuple[str, str], str]:
    """Операции из схемы, которую FastAPI строит по реальным маршрутам приложения."""
    settings = Settings(jwt_secret="contract-test-secret-0123456789abcdef")
    generated = create_app(settings, run_background_tasks=False).openapi()
    prefix = settings.api_prefix
    return {
        (method.upper(), path.removeprefix(prefix)): operation["operationId"]
        for path, item in generated["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def test_every_contract_operation_is_implemented_with_same_operation_id():
    assert app_operations() == contract_operations()


def test_contract_extension_reuses_shared_error_responses():
    spec = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in HTTP_METHODS:
                continue
            for code, response in operation["responses"].items():
                if code.startswith(("4", "5")):
                    assert "$ref" in response, f"{method.upper()} {path} {code}: нужен $ref"
