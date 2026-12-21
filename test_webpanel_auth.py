import time

import pytest
import yaml

import multidisk_filebalancer as mdfb
from multidisk_filebalancer import _create_webpanel_app

USERNAME = "alice"
PASSWORD = "correct horse battery"


def _write_config(path, **webpanel):
    cfg = {
        "src": "/tmp/src",
        "disks": [{"name": "disk1", "path": "/tmp/disk1"}],
        "webpanel": {"enabled": True, "host": "127.0.0.1", "port": 5000, **webpanel},
        "filebrowser": {"enabled": False, "username": "admin", "password": "fb-secret-123"},
        "webdav_server": {"enabled": False, "username": "dav", "password": "dav-secret-123"},
        "sftp_server": {"enabled": False, "username": "sftp", "password": "sftp-secret-123"},
    }
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f)


def _read_config(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    _write_config(path, username=USERNAME, password=PASSWORD)
    monkeypatch.setattr(mdfb, "config_path", str(path))
    return path


@pytest.fixture
def app(config_file):
    webpanel_app = _create_webpanel_app()
    webpanel_app.config['TESTING'] = True
    return webpanel_app


@pytest.fixture
def client(app):
    return app.test_client()


def _login(client, username=USERNAME, password=PASSWORD):
    return client.post('/login', json={"username": username, "password": password})


def test_unauthenticated_access_denied(client):
    res = client.get('/', follow_redirects=False)
    assert res.status_code in (302, 303)
    assert '/login' in res.location

    res = client.get('/panel', follow_redirects=False)
    assert res.status_code in (302, 303)
    assert '/login' in res.location

    res = client.get('/api/config')
    assert res.status_code == 401
    assert res.get_json() == {"error": "Unauthorized"}

    res = client.get('/api/stats')
    assert res.status_code == 401
    assert res.get_json() == {"error": "Unauthorized"}


def test_public_routes_allowed(client):
    assert client.get('/webpanel.css').status_code == 200
    assert client.get('/webpanel.js').status_code == 200
    assert client.get('/login').status_code == 200


def test_login_invalid_credentials(client):
    res = _login(client, "wronguser", "wrongpassword")
    assert res.status_code == 401
    assert "error" in res.get_json()


def test_login_and_authenticated_access(client):
    res = _login(client)
    assert res.status_code == 200
    assert res.get_json().get("success") is True

    assert client.get('/panel', follow_redirects=False).status_code == 200
    assert client.get('/api/config').status_code == 200
    assert client.get('/api/stats').status_code == 200


def test_logout(client):
    _login(client)
    assert client.get('/api/stats').status_code == 200

    assert client.post('/logout', json={}).status_code == 200
    assert client.get('/api/stats').status_code == 401


def test_session_timeout_after_30_minutes(client):
    _login(client)
    assert client.get('/api/stats').status_code == 200

    with client.session_transaction() as sess:
        sess['login_time'] = time.time() - 1801

    res = client.get('/api/stats')
    assert res.status_code == 401
    assert res.get_json().get("error") == "Session expired"


def test_inactivity_timeout_after_30_minutes(client):
    _login(client)
    assert client.get('/api/stats').status_code == 200

    with client.session_transaction() as sess:
        sess['last_activity'] = time.time() - 1801

    res = client.get('/api/stats')
    assert res.status_code == 401
    assert res.get_json().get("error") == "Session expired"


# 1. No default password


@pytest.mark.parametrize("password", [None, "", "changeme"])
def test_no_default_password(config_file, password):
    webpanel = {"username": "admin"}
    if password is not None:
        webpanel["password"] = password
    _write_config(config_file, **webpanel)
    client = _create_webpanel_app().test_client()

    res = _login(client, "admin", "changeme")
    assert res.status_code == 503
    assert "password" in res.get_json()["error"]
    assert client.get('/api/stats').status_code == 401


def test_password_problem_rules():
    assert mdfb._webpanel_password_problem("") is not None
    assert mdfb._webpanel_password_problem("changeme") is not None
    assert mdfb._webpanel_password_problem("short") is not None
    assert mdfb._webpanel_password_problem("long enough pw") is None


def test_wizard_config_survives_quotes(tmp_path):
    path = tmp_path / "wizard.yml"
    mdfb.save_config_if_missing(
        {"src": "/x", "disks": [{"name": "a", "path": "/a"}],
         "webpanel": {"username": "o'neil", "password": "it's a 'secret'"}},
        config_path=str(path),
    )
    cfg = _read_config(path)
    assert cfg["webpanel"]["username"] == "o'neil"
    assert cfg["webpanel"]["password"] == "it's a 'secret'"


# 2. Brute force protection


def test_lockout_after_repeated_failures(client):
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES):
        assert _login(client, USERNAME, "wrong").status_code == 401

    res = _login(client, USERNAME, "wrong")
    assert res.status_code == 429
    assert int(res.headers["Retry-After"]) > 0

    # Even the correct password is refused while locked out.
    assert _login(client).status_code == 429


def test_lockout_is_per_client(client):
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES):
        _login(client, USERNAME, "wrong")
    assert _login(client).status_code == 429

    other = client.application.test_client()
    res = other.post('/login', json={"username": USERNAME, "password": PASSWORD},
                     environ_base={"REMOTE_ADDR": "10.0.0.2"})
    assert res.status_code == 200


def test_successful_login_resets_failure_count(client):
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES - 1):
        _login(client, USERNAME, "wrong")
    assert _login(client).status_code == 200
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES - 1):
        assert _login(client, USERNAME, "wrong").status_code == 401


# 3. Passwords are not sent to the browser


def test_api_config_hides_passwords(client):
    _login(client)
    res = client.get('/api/config')
    body = res.get_data(as_text=True)
    for secret in (PASSWORD, "fb-secret-123", "dav-secret-123", "sftp-secret-123"):
        assert secret not in body
    data = res.get_json()
    assert data["config"]["webpanel"]["password"] == ""
    assert data["meta"]["secrets_set"]["webpanel"] is True
    assert data["meta"]["secrets_set"]["webdav_server"] is True


# 4. An empty password field keeps the stored password


def test_saving_with_empty_passwords_keeps_them(client, config_file):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    res = client.put('/api/config', json={"config": cfg})
    assert res.status_code == 200
    assert PASSWORD not in res.get_data(as_text=True)

    saved = _read_config(config_file)
    assert saved["webpanel"]["password"] == PASSWORD
    assert saved["filebrowser"]["password"] == "fb-secret-123"
    assert saved["webdav_server"]["password"] == "dav-secret-123"
    assert saved["sftp_server"]["password"] == "sftp-secret-123"

    assert client.get('/api/stats').status_code == 200


def test_saving_weak_password_is_refused(client, config_file):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    for weak in ("changeme", "short"):
        cfg["webpanel"]["password"] = weak
        assert client.put('/api/config', json={"config": cfg}).status_code == 400
    assert _read_config(config_file)["webpanel"]["password"] == PASSWORD


# 5. Changing the password logs out other sessions


def test_password_change_on_disk_logs_out_sessions(client, config_file):
    _login(client)
    assert client.get('/api/stats').status_code == 200

    _write_config(config_file, username=USERNAME, password="a brand new password")
    res = client.get('/api/stats')
    assert res.status_code == 401
    assert res.get_json().get("error") == "Session expired"


def test_password_change_via_panel_keeps_own_session_only(app, config_file):
    me = app.test_client()
    other = app.test_client()
    _login(me)
    _login(other)

    cfg = me.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "a brand new password"
    assert me.put('/api/config', json={"config": cfg}).status_code == 200

    assert me.get('/api/stats').status_code == 200
    assert other.get('/api/stats').status_code == 401
    assert _login(other).status_code == 401
    assert _login(other, USERNAME, "a brand new password").status_code == 200


def test_whitespace_only_password_keeps_stored_password(client, config_file):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "        "
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    assert _read_config(config_file)["webpanel"]["password"] == PASSWORD


@pytest.mark.parametrize("password", ["changeme ", " short  "])
def test_saving_password_that_trims_to_invalid_is_refused(client, config_file, password):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = password
    assert client.put('/api/config', json={"config": cfg}).status_code == 400
    assert _read_config(config_file)["webpanel"]["password"] == PASSWORD


def test_padded_changeme_on_disk_is_not_usable(config_file):
    _write_config(config_file, username="admin", password=" changeme ")
    client = _create_webpanel_app().test_client()
    assert _login(client, "admin", "changeme").status_code == 503
