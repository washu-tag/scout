"""GET /api/config: the settings the SPA reads before it renders."""

from fastapi.testclient import TestClient

from scout_report_viewer.app import create_app
from scout_report_viewer.config import Settings, settings


def test_product_name_defaults_to_xnat(monkeypatch):
    monkeypatch.delenv("REPORT_VIEWER_PRODUCT_NAME", raising=False)
    assert Settings().product_name == "XNAT"


def test_config_names_the_platform(monkeypatch):
    monkeypatch.setattr(settings, "product_name", " Example Imaging ")
    with TestClient(create_app()) as client:
        assert client.get("/api/config").json()["productName"] == "Example Imaging"


def test_config_names_xnat_when_the_setting_is_blank(monkeypatch):
    monkeypatch.setattr(settings, "product_name", " ")
    with TestClient(create_app()) as client:
        assert client.get("/api/config").json()["productName"] == "XNAT"
