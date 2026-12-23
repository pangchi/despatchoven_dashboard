"""Several dashboard users with roles (3.7). Simulator, no DB: pytest -q"""
import os

import pytest
from werkzeug.security import generate_password_hash

API_KEY = "testkey_abcdefghijklmnopqrstuvwxyz"
HDR = {"X-Requested-With": "p3-dashboard"}


@pytest.fixture
def app(tmp_path):
    saved = dict(os.environ)
    env = tmp_path / ".env"
    env.write_text("\n".join([
        "SECRET_KEY=" + "x" * 32, f"API_KEYS=scada:{API_KEY}", "WEB_USERNAME=admin",
        f"WEB_PASSWORD_HASH='{generate_password_hash('adminpass1')}'",
        "SERIAL_PORT=SIMULATOR", "START_POLLER=false", "DB_HOST=127.0.0.1", "DB_PORT=1",
        "PROFILE_WRITE_ENABLED=true", "LOCAL_NETWORKS=",
    ]) + "\n")
    for k in list(os.environ):
        if k.startswith(("DB_", "SERIAL_", "OVENS", "MODBUS_", "API_KEYS", "WEB_", "START_POLLER", "SECRET_KEY",
                         "USERS_FILE", "LOCAL_", "PROFILE_WRITE")):
            del os.environ[k]
    try:
        from app import create_app
        from app.config import Config
        a = create_app(Config(env))
        a.testing = True
        for o in a.extensions["p3"].ovens.enabled():
            o.poll(a.extensions["p3"].poller)
        yield a
    finally:
        os.environ.clear()
        os.environ.update(saved)


def login(app, user, pw):
    c = app.test_client()
    r = c.post("/login", data={"username": user, "password": pw})
    return c, r


def test_admin_manages_users_and_roles_apply(app):
    admin, r = login(app, "admin", "adminpass1")
    assert r.status_code == 302
    d = admin.post("/api/v1/settings/users", headers=HDR,
                   json={"username": "maria", "name": "Maria Tan", "role": "operator", "password": "operator pw 1"}).get_json()
    assert [u["username"] for u in d["users"]] == ["admin", "maria"] and d["users"][0]["builtin"]
    admin.post("/api/v1/settings/users", headers=HDR, json={"username": "view1", "role": "viewer", "password": "viewer pw 1"})
    assert oct(os.stat(app.config["P3"].USERS_FILE).st_mode)[-3:] == "600"
    assert "hash" not in d["users"][1]

    op, r = login(app, "maria", "operator pw 1")
    assert r.status_code == 302
    assert op.post("/api/v1/control/setpoint", headers=HDR, json={"value": 60}).status_code == 200     # operator controls
    assert op.get("/api/v1/settings").status_code == 403                                                # no settings
    assert op.get("/settings").status_code == 403 and b"administrator" in op.get("/settings").data
    assert op.get("/api/v1/profiles").get_json()["can_write"] is False                               # 3.8: engineers edit
    r = op.delete("/api/v1/profiles/3", headers=HDR)
    assert r.status_code == 403 and "engineer" in r.get_json()["error"]
    admin.post("/api/v1/settings/users", headers=HDR, json={"username": "eng", "role": "engineer", "password": "engineer pw 1"})
    en, _ = login(app, "eng", "engineer pw 1")
    assert en.get("/api/v1/profiles").get_json()["can_write"] is True
    p3 = en.get("/api/v1/profiles/3").get_json()
    r = en.put("/api/v1/profiles/7", headers=HDR, json={"profile": dict(p3, name="BY ENG"), "reason": "create"})
    assert r.status_code == 200 and r.get_json()["verified"], r.get_json()
    assert en.get("/api/v1/settings").status_code == 403
    assert en.post("/api/v1/control/setpoint", headers=HDR, json={"value": 70}).status_code == 200
    assert op.get("/account").status_code == 200

    vw, _ = login(app, "view1", "viewer pw 1")
    assert vw.get("/api/v1/status").status_code == 200
    r = vw.post("/api/v1/control/setpoint", headers=HDR, json={"value": 60})
    assert r.status_code == 403 and "view only" in r.get_json()["error"]
    assert vw.get("/api/v1/profiles").get_json()["can_write"] is False
    assert vw.put("/api/v1/profiles/5", headers=HDR, json={}).status_code == 403

    # disabling signs the user out at once
    admin.patch("/api/v1/settings/users/maria", headers=HDR, json={"enabled": False})
    assert op.get("/api/v1/status").status_code == 401
    _, r = login(app, "maria", "operator pw 1")
    assert r.status_code == 200 and b"disabled" in r.data

    # own password change, then the old password stops working
    r = vw.post("/api/v1/settings/password", headers=HDR,
                json={"current": "viewer pw 1", "new": "a better one 2", "confirm": "a better one 2"})
    assert r.status_code == 200, r.get_json()
    assert vw.get("/api/v1/status").status_code == 200                       # this browser stays signed in
    assert login(app, "view1", "viewer pw 1")[1].status_code == 200          # old password: back on the form
    assert login(app, "view1", "a better one 2")[1].status_code == 302

    # the built-in admin cannot be removed; promoting a user gives settings access
    assert admin.delete("/api/v1/settings/users/admin", headers=HDR).status_code == 400
    admin.patch("/api/v1/settings/users/view1", headers=HDR, json={"role": "admin"})
    v2, _ = login(app, "view1", "a better one 2")
    assert v2.get("/api/v1/settings").status_code == 200
    d = admin.delete("/api/v1/settings/users/view1", headers=HDR).get_json()
    assert [u["username"] for u in d["users"]] == ["admin", "maria", "eng"]
    assert v2.get("/api/v1/status").status_code == 401


def test_user_validation(app):
    admin, _ = login(app, "admin", "adminpass1")
    bad = [{"username": "a b", "role": "viewer", "password": "long enough 1"},
           {"username": "Admin", "role": "viewer", "password": "long enough 1"},
           {"username": "x", "role": "boss", "password": "long enough 1"},
           {"username": "x", "role": "viewer", "password": "short"}]
    for b in bad:
        assert admin.post("/api/v1/settings/users", headers=HDR, json=b).status_code == 400, b
    assert app.test_client().get("/api/v1/settings/users", headers={"X-API-Key": API_KEY}).status_code == 401


def test_users_in_full_settings_backup(app):
    import json
    admin, _ = login(app, "admin", "adminpass1")
    admin.post("/api/v1/settings/users", headers=HDR, json={"username": "maria", "role": "operator", "password": "operator pw 1"})
    doc = json.loads(admin.get("/api/v1/settings/export?secrets=1", headers=HDR).get_data())
    assert [u["username"] for u in doc["secrets"]["users"]] == ["maria"]
    admin.delete("/api/v1/settings/users/maria", headers=HDR)
    r = admin.post("/api/v1/settings/import-secrets", headers=HDR, json=doc["secrets"])
    assert r.get_json()["changed"] == ["users"]
    assert login(app, "maria", "operator pw 1")[1].status_code == 302
