"""Tests for /api/search pagination"""
import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

import api as api_module
import mam_api


class FakeUser(UserMixin):
    id = 1
    username = "tester"
    role = "user"


def make_client(monkeypatch, results):
    monkeypatch.setattr(mam_api, "mam_torrent_search", lambda **kwargs: results)
    app = Flask(__name__)
    app.secret_key = "test"
    login = LoginManager(app)
    login.user_loader(lambda uid: FakeUser())
    app.register_blueprint(api_module.api, url_prefix="/api")

    @app.route("/login")
    def do_login():
        from flask_login import login_user
        login_user(FakeUser())
        return "ok"

    c = app.test_client()
    c.get("/login")
    return c


def rows(n):
    return [{"id": i, "title": f"Book {i}"} for i in range(n)]


def test_pagination_uses_mams_found_count(monkeypatch):
    c = make_client(monkeypatch, {"data": rows(100), "total": 100, "found": 303, "mainCats": [14]})
    data = c.post("/api/search", json={"query": "fourth wing", "page": 1}).get_json()["data"]
    assert data["total"] == 100
    assert data["found"] == 303
    p = data["pagination"]
    assert (p["total_results"], p["total_pages"], p["has_more"], p["showing"]) == (303, 4, True, 100)


def test_last_page_has_no_more(monkeypatch):
    c = make_client(monkeypatch, {"data": rows(3), "total": 303, "found": 303, "mainCats": [14]})
    data = c.post("/api/search", json={"query": "fourth wing", "page": 4}).get_json()["data"]
    assert data["found"] == 303
    assert data["pagination"]["has_more"] is False


def test_falls_back_to_total_without_found(monkeypatch):
    c = make_client(monkeypatch, {"data": rows(42), "total": 42, "mainCats": [14]})
    data = c.post("/api/search", json={"query": "x"}).get_json()["data"]
    assert data["found"] == 42
    assert data["pagination"]["total_pages"] == 1
    assert data["pagination"]["has_more"] is False


def test_fetch_all_never_has_more(monkeypatch):
    c = make_client(monkeypatch, {"data": rows(303), "total": 303, "found": 303, "mainCats": [14]})
    data = c.post("/api/search", json={"query": "x", "fetch_all": True}).get_json()["data"]
    assert data["pagination"]["has_more"] is False


def test_no_results(monkeypatch):
    c = make_client(monkeypatch, "NO RESULTS FOUND")
    data = c.post("/api/search", json={"query": "nothing"}).get_json()["data"]
    assert data["found"] == 0 and data["data"] == []
