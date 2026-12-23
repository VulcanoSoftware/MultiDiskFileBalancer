import time

import pytest
import yaml

from werkzeug.security import check_password_hash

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


def _stored_secret_matches(path, plain):
    webpanel = _read_config(path)["webpanel"]
    assert "password" not in webpanel, "plain password must not stay in config.yml"
    return check_password_hash(webpanel["password_hash"], plain)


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
    assert mdfb._webpanel_pass_problem("") == "missing"
    assert mdfb._webpanel_pass_problem("changeme") == "insecure"
    assert mdfb._webpanel_pass_problem("short") == "too_short"
    assert mdfb._webpanel_pass_problem("long enough pw") is None


def test_wizard_config_survives_quotes(tmp_path):
    path = tmp_path / "wizard.yml"
    mdfb.save_config_if_missing(
        {"src": "/x", "disks": [{"name": "a", "path": "/a"}],
         "webpanel": {"username": "o'neil", "password_hash": "scrypt:it's a 'hash'"}},
        config_path=str(path),
    )
    cfg = _read_config(path)
    assert cfg["webpanel"]["username"] == "o'neil"
    assert cfg["webpanel"]["password_hash"] == "scrypt:it's a 'hash'"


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
    assert _stored_secret_matches(config_file, PASSWORD)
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
    assert _stored_secret_matches(config_file, PASSWORD)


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
    assert _stored_secret_matches(config_file, PASSWORD)


@pytest.mark.parametrize("password", ["changeme ", " short  "])
def test_saving_password_that_trims_to_invalid_is_refused(client, config_file, password):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = password
    assert client.put('/api/config', json={"config": cfg}).status_code == 400
    assert _stored_secret_matches(config_file, PASSWORD)


def test_padded_changeme_on_disk_is_not_usable(config_file):
    _write_config(config_file, username="admin", password=" changeme ")
    client = _create_webpanel_app().test_client()
    assert _login(client, "admin", "changeme").status_code == 503


# Hashed storage


def test_plain_password_is_replaced_by_hash(client, config_file):
    assert "password" in _read_config(config_file)["webpanel"]
    assert _login(client).status_code == 200
    assert _stored_secret_matches(config_file, PASSWORD)
    # Logging in again works from the hash alone.
    other = client.application.test_client()
    assert _login(other).status_code == 200


def test_api_never_returns_hash(client, config_file):
    _login(client)
    stored_hash = _read_config(config_file)["webpanel"]["password_hash"]
    body = client.get('/api/config').get_data(as_text=True)
    assert stored_hash not in body
    assert "password_hash" not in body


def test_browser_cannot_set_hash_directly(client, config_file):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password_hash"] = mdfb._webpanel_hash_pass("attacker chosen")
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    assert _stored_secret_matches(config_file, PASSWORD)


def test_restoring_old_password_does_not_revive_sessions(app, config_file):
    me = app.test_client()
    _login(me)
    _write_config(config_file, username=USERNAME, password="a brand new password")
    assert me.get('/api/stats').status_code == 401
    _write_config(config_file, username=USERNAME, password=PASSWORD)
    with me.session_transaction() as sess:
        assert not sess.get('authenticated')
    _login(me)
    assert me.get('/api/stats').status_code == 200
    other = app.test_client()
    _login(other)
    _write_config(config_file, username=USERNAME, password="third password!")
    assert app.test_client().get('/login').status_code == 200  # any request notices the change
    assert _login(app.test_client(), USERNAME, "third password!").status_code == 200
    _write_config(config_file, username=USERNAME, password=PASSWORD)
    assert other.get('/api/stats').status_code == 401


def test_startup_log_redacts_secrets(tmp_path, capsys):
    path = tmp_path / "config.yml"
    _write_config(path, username=USERNAME, password=PASSWORD, password_hash="scrypt:abc$def")
    mdfb.read_config(str(path))
    out = capsys.readouterr().out
    for secret in (PASSWORD, "scrypt:abc$def", "fb-secret-123", "dav-secret-123", "sftp-secret-123"):
        assert secret not in out
    assert USERNAME in out


def test_startup_hashes_plain_password(config_file):
    cfg = _read_config(config_file)
    out = mdfb._ensure_webpanel_login(cfg, "")
    assert "password" not in out["webpanel"]
    assert check_password_hash(out["webpanel"]["password_hash"], PASSWORD)
    assert _stored_secret_matches(config_file, PASSWORD)


# Logout revokes the session on the server


def test_cookie_copied_before_logout_is_rejected(client):
    _login(client)
    assert client.get('/api/stats').status_code == 200
    with client.session_transaction() as sess:
        stolen = dict(sess)

    assert client.post('/logout', json={}).status_code == 200

    with client.session_transaction() as sess:
        sess.update(stolen)
    res = client.get('/api/stats')
    assert res.status_code == 401


def test_response_finishing_after_logout_does_not_revive_session(app):
    browser = app.test_client()
    _login(browser)
    with browser.session_transaction() as sess:
        in_flight = dict(sess)  # cookie an in-flight request would write back

    assert browser.post('/logout', json={}).status_code == 200
    with browser.session_transaction() as sess:
        sess.update(in_flight)
    assert browser.get('/api/stats').status_code == 401


def test_logout_of_one_session_keeps_the_other(app):
    a = app.test_client()
    b = app.test_client()
    _login(a)
    _login(b)
    a.post('/logout', json={})
    assert a.get('/api/stats').status_code == 401
    assert b.get('/api/stats').status_code == 200


def test_new_login_ends_previous_session_of_same_browser(client):
    _login(client)
    with client.session_transaction() as sess:
        first = dict(sess)
    _login(client)
    with client.session_transaction() as sess:
        sess.clear()
        sess.update(first)
    assert client.get('/api/stats').status_code == 401


# Second CodeRabbit review


def test_enabling_service_without_password_is_refused(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["webdav_server"].pop("password")
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webdav_server"]["enabled"] = True
    res = client.put('/api/config', json={"config": cfg})
    assert res.status_code == 400
    assert "WebDAV" in res.get_json()["error"]


def test_blank_service_password_gets_no_default(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["sftp_server"].pop("password")
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    saved = _read_config(config_file)
    assert "password" not in saved["sftp_server"]
    assert saved["webdav_server"]["password"] == "dav-secret-123"


def test_login_works_when_config_is_read_only(app, config_file, monkeypatch):
    def refuse(_cfg):
        raise PermissionError("read-only")
    monkeypatch.setattr(mdfb, "_save_config_to_disk", refuse)
    client = app.test_client()
    assert _login(client).status_code == 200
    for _ in range(3):
        assert client.get('/api/stats').status_code == 200


def test_credential_change_rotates_session_id(app, config_file):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    cfg = me.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "a brand new password"
    assert me.put('/api/config', json={"config": cfg}).status_code == 200
    with me.session_transaction() as sess:
        new_cookie = dict(sess)
    assert new_cookie["sid"] != old_cookie["sid"]
    assert new_cookie["login_time"] == old_cookie["login_time"]

    # A request still carrying the old cookie fails...
    late = app.test_client()
    with late.session_transaction() as sess:
        sess.update(old_cookie)
    assert late.get('/api/stats').status_code == 401
    # ...without logging out the browser that changed the password.
    assert me.get('/api/stats').status_code == 200


def test_json_logout_does_not_redirect(client):
    _login(client)
    res = client.post('/logout', json={})
    assert res.status_code == 200
    assert res.get_json() == {"success": True}


def test_config_save_is_atomic(tmp_path, monkeypatch):
    import os
    path = tmp_path / "config.yml"
    path.write_text("old: true\n", encoding="utf-8")
    os.chmod(path, 0o600)
    monkeypatch.setattr(mdfb, "config_path", str(path))
    mdfb._save_config_to_disk({"new": True})
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {"new": True}
    assert oct(os.stat(path).st_mode & 0o777) == oct(0o600)
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


def test_startup_hashes_plain_password_with_panel_disabled(config_file):
    _write_config(config_file, username=USERNAME, password=PASSWORD, enabled=False)
    mdfb._ensure_webpanel_login(_read_config(config_file), "")
    assert _stored_secret_matches(config_file, PASSWORD)


def test_validation_error_message_is_returned(client):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["disks"] = []
    res = client.put('/api/config', json={"config": cfg})
    assert res.status_code == 400
    assert res.get_json()["error"] == "disks is required and must contain at least 1 item"


# Third CodeRabbit review


def test_config_temp_file_is_private_while_writing(tmp_path, monkeypatch):
    import os
    path = tmp_path / "config.yml"
    path.write_text("old: true\n", encoding="utf-8")
    os.chmod(path, 0o644)
    monkeypatch.setattr(mdfb, "config_path", str(path))
    seen = []
    real_dump = mdfb.yaml.safe_dump

    def spy(data, stream, **kw):
        seen.append(os.fstat(stream.fileno()).st_mode & 0o777)
        return real_dump(data, stream, **kw)

    monkeypatch.setattr(mdfb.yaml, "safe_dump", spy)
    mdfb._save_config_to_disk({"new": True})
    assert seen == [0o600]
    # The finished file keeps the mode it had before.
    assert os.stat(path).st_mode & 0o777 == 0o644


def test_config_save_follows_symlink(tmp_path, monkeypatch):
    import os
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real = real_dir / "config.yml"
    real.write_text("old: true\n", encoding="utf-8")
    link = tmp_path / "config.yml"
    link.symlink_to(real)
    monkeypatch.setattr(mdfb, "config_path", str(link))
    mdfb._save_config_to_disk({"new": True})
    assert link.is_symlink()
    assert yaml.safe_load(real.read_text(encoding="utf-8")) == {"new": True}
    assert sorted(p.name for p in real_dir.iterdir()) == ["config.yml"]


def test_logout_during_password_save_does_not_revive_session(app, config_file, monkeypatch):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        cookie = dict(sess)
    real_save = mdfb._save_config_to_disk

    def save_then_logout(cfg):
        real_save(cfg)
        other_tab = app.test_client()
        with other_tab.session_transaction() as sess:
            sess.update(cookie)
        other_tab.post('/logout', json={})

    monkeypatch.setattr(mdfb, "_save_config_to_disk", save_then_logout)
    cfg = me.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "a brand new password"
    res = me.put('/api/config', json={"config": cfg})
    assert res.status_code == 401
    monkeypatch.setattr(mdfb, "_save_config_to_disk", real_save)
    assert me.get('/api/stats').status_code == 401


def test_save_admitted_before_password_change_is_refused(app, config_file, monkeypatch):
    old_writer = app.test_client()
    admin = app.test_client()
    _login(old_writer)
    _login(admin)
    real_hash = mdfb._webpanel_hash_pass
    calls = []

    def hash_and_let_admin_rotate(value):
        # old_writer has passed the login check; now admin changes the password.
        if not calls:
            calls.append(value)
            cfg = admin.get('/api/config').get_json()["config"]
            cfg["webpanel"]["password"] = "admin rotated password"
            assert admin.put('/api/config', json={"config": cfg}).status_code == 200
        return real_hash(value)

    monkeypatch.setattr(mdfb, "_webpanel_hash_pass", hash_and_let_admin_rotate)
    cfg = old_writer.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "old writer password"
    assert old_writer.put('/api/config', json={"config": cfg}).status_code == 401
    assert _stored_secret_matches(config_file, "admin rotated password")
    assert admin.get('/api/stats').status_code == 200


# Fourth CodeRabbit review


def test_logout_with_pre_rotation_cookie_ends_replacement(app, config_file):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    cfg = me.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "a brand new password"
    assert me.put('/api/config', json={"config": cfg}).status_code == 200
    # A logout sent before the save response arrived still has the old cookie.
    other_tab = app.test_client()
    with other_tab.session_transaction() as sess:
        sess.update(old_cookie)
    assert other_tab.post('/logout', json={}).status_code == 200
    assert me.get('/api/stats').status_code == 401


def _find_closure_dict(func, key, seen=None):
    """Find the dict holding `key` among the variables a view function closes over."""
    seen = seen if seen is not None else set()
    if id(func) in seen:
        return None
    seen.add(id(func))
    for cell in (getattr(func, "__closure__", None) or ()):
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if isinstance(value, dict) and key in value:
            return value
        if callable(value) and hasattr(value, "__closure__"):
            found = _find_closure_dict(value, key, seen)
            if found is not None:
                return found
    return None


def test_failure_records_of_inactive_clients_expire(app, config_file, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(mdfb.time, "time", lambda: clock[0])
    client = app.test_client()
    client.post('/login', json={"username": USERNAME, "password": "wrong"},
                environ_base={"REMOTE_ADDR": "10.0.0.1"})
    clock[0] += mdfb.WEBPANEL_LOGIN_WINDOW_SECONDS + 120
    client.post('/login', json={"username": USERNAME, "password": "wrong"},
                environ_base={"REMOTE_ADDR": "10.0.0.2"})
    failures = _find_closure_dict(app.view_functions['login_page'], "10.0.0.2")
    assert failures is not None
    assert "10.0.0.1" not in failures


def test_published_filebrowser_example_password_is_refused():
    import os
    assert mdfb._filebrowser_check_password("changeme123456") == (None, "known_default")
    assert mdfb._filebrowser_check_password("short") == (None, "too_short")
    assert mdfb._filebrowser_check_password("  ") == (None, "empty")
    assert mdfb._filebrowser_check_password(" a long enough secret ") == ("a long enough secret", None)
    generator = os.path.join(os.path.dirname(mdfb.__file__), "config_generator_website", "script.js")
    with open(generator, encoding="utf-8") as f:
        assert "changeme123456" not in f.read()


# Fifth CodeRabbit review


def _change_password(client, password="a brand new password"):
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = password
    assert client.put('/api/config', json={"config": cfg}).status_code == 200


def _sets_session_cookie(response):
    return any(h.startswith("session=") for h in response.headers.getlist("Set-Cookie"))


def test_stale_request_after_rotation_leaves_cookie_alone(app, config_file):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    _change_password(me)
    # A poll sent with the old cookie is answered after the save.
    stale = app.test_client()
    with stale.session_transaction() as sess:
        sess.update(old_cookie)
    res = stale.get('/api/stats')
    assert res.status_code == 401
    # Its response must not delete the browser's (replacement) cookie.
    assert not _sets_session_cookie(res)
    assert me.get('/api/stats').status_code == 200


def test_request_admitted_before_rotation_does_not_restore_old_cookie(app, config_file, monkeypatch):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    real_mask = mdfb._mask_config_secrets
    calls = []

    def mask_after_password_change(cfg):
        # The old-cookie request has passed the login check; now the save lands.
        if not calls:
            calls.append(1)
            _change_password(me)
        return real_mask(cfg)

    stale = app.test_client()
    with stale.session_transaction() as sess:
        sess.update(old_cookie)
    monkeypatch.setattr(mdfb, "_mask_config_secrets", mask_after_password_change)
    res = stale.get('/api/config')
    monkeypatch.setattr(mdfb, "_mask_config_secrets", real_mask)
    assert res.status_code == 200
    assert calls
    # Its response must not put the old cookie back over the replacement.
    assert not _sets_session_cookie(res)
    assert me.get('/api/stats').status_code == 200


def test_login_and_logout_with_rotated_cookie_still_set_cookie(app, config_file):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    _change_password(me)
    tab = app.test_client()
    with tab.session_transaction() as sess:
        sess.update(old_cookie)
    res = tab.post('/login', json={"username": USERNAME, "password": "a brand new password"})
    assert res.status_code == 200 and _sets_session_cookie(res)
    assert tab.get('/api/stats').status_code == 200

    other = app.test_client()
    with other.session_transaction() as sess:
        sess.update(old_cookie)
    res = other.post('/logout', json={})
    assert res.status_code == 200 and _sets_session_cookie(res)


def test_read_only_config_file_is_not_replaced(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    path.write_text("webpanel:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(mdfb, "config_path", str(path))
    real_access = mdfb.os.access
    # Tests may run as root, which can write any file: pretend it is read-only.
    monkeypatch.setattr(
        mdfb.os, "access",
        lambda p, mode, *a, **k: False if (p == str(path) and mode == mdfb.os.W_OK) else real_access(p, mode, *a, **k),
    )
    with pytest.raises(PermissionError):
        mdfb._save_config_to_disk({"webpanel": {"enabled": False}})
    assert path.read_text(encoding="utf-8") == "webpanel:\n  enabled: true\n"
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


# Sixth CodeRabbit review


def test_skipped_cookie_write_keeps_vary_cookie(app, config_file, monkeypatch):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    _change_password(me)
    stale = app.test_client()
    with stale.session_transaction() as sess:
        sess.update(old_cookie)
    res = stale.get('/api/stats')
    assert not _sets_session_cookie(res)
    assert "Cookie" in res.headers.get("Vary", "")


def test_blank_password_is_not_paired_with_another_username():
    on_disk = {"filebrowser": {"username": "newadmin", "password": "provisioned secret 1"}}
    incoming = {"filebrowser": {"username": "admin", "password": ""}}
    merged = mdfb._merge_config_secrets(incoming, on_disk)
    assert "password" not in merged["filebrowser"]
    # Same account (also when the default name is left out): password kept.
    same = mdfb._merge_config_secrets({"filebrowser": {"password": ""}},
                                      {"filebrowser": {"username": "admin", "password": "provisioned secret 1"}})
    assert same["filebrowser"]["password"] == "provisioned secret 1"
    sftp = mdfb._merge_config_secrets({"sftp_server": {"username": "raiduser", "password": ""}},
                                      {"sftp_server": {"password": "sftp secret 12345"}})
    assert sftp["sftp_server"]["password"] == "sftp secret 12345"


def test_orphaned_temp_config_files_are_removed(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    path.write_text("settings: {}\n", encoding="utf-8")
    monkeypatch.setattr(mdfb, "config_path", str(path))
    old = tmp_path / ".config.yml.abc123.tmp"
    old.write_text("webdav_server:\n  password: leaked\n", encoding="utf-8")
    past = time.time() - 3600
    import os
    os.utime(old, (past, past))
    fresh = tmp_path / ".config.yml.def456.tmp"
    fresh.write_text("in progress\n", encoding="utf-8")
    other = tmp_path / "notes.tmp"
    other.write_text("keep\n", encoding="utf-8")
    mdfb._save_config_to_disk({"settings": {"a": 1}})
    assert not old.exists()
    assert fresh.exists() and other.exists()
    assert _read_config(path) == {"settings": {"a": 1}}


# Seventh CodeRabbit review


def test_filebrowser_account_change_without_password_is_refused(client, config_file):
    _login(client)
    for field, value in (("username", "someone-else"), ("state_dir", "/srv/other-filebrowser")):
        cfg = client.get('/api/config').get_json()["config"]
        cfg["filebrowser"][field] = value
        res = client.put('/api/config', json={"config": cfg})
        assert res.status_code == 400
        assert "Filebrowser" in res.get_json()["error"]
        saved = _read_config(config_file)["filebrowser"]
        assert saved["password"] == "fb-secret-123" and saved.get(field) != value
    # With a new password the change is fine.
    cfg = client.get('/api/config').get_json()["config"]
    cfg["filebrowser"]["username"] = "someone-else"
    cfg["filebrowser"]["password"] = "a new filebrowser pw"
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    saved = _read_config(config_file)["filebrowser"]
    assert saved["username"] == "someone-else" and saved["password"] == "a new filebrowser pw"


def test_kept_password_keeps_its_setup_state(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["filebrowser"]["credentials_initialized"] = True
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    # A form loaded before Filebrowser finished its setup.
    cfg["filebrowser"]["credentials_initialized"] = False
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    saved = _read_config(config_file)["filebrowser"]
    assert saved["password"] == "fb-secret-123"
    assert saved["credentials_initialized"] is True


def test_service_with_password_always_names_its_user(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["webdav_server"].pop("username")
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webdav_server"]["enabled"] = True
    cfg["webdav_server"]["username"] = ""
    assert client.put('/api/config', json={"config": cfg}).status_code == 200
    saved = _read_config(config_file)["webdav_server"]
    # WebDAV only asks for a login when both are set.
    assert saved["username"] == "admin" and saved["password"] == "dav-secret-123"


def test_save_is_refused_when_access_rules_cannot_be_copied(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    path.write_text("settings: {}\n", encoding="utf-8")
    monkeypatch.setattr(mdfb, "config_path", str(path))
    monkeypatch.setattr(mdfb, "_copy_config_file_owner_and_mode", lambda target, tmp: False)
    with pytest.raises(PermissionError):
        mdfb._save_config_to_disk({"settings": {"a": 1}})
    assert path.read_text(encoding="utf-8") == "settings: {}\n"
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


class _FakeXattrs:
    """In-memory extended attributes, so ACL handling can be tested without a real ACL file system."""

    def __init__(self, monkeypatch, store, fail_set=False):
        self.store = store
        self.fail_set = fail_set
        monkeypatch.setattr(mdfb.os, "listxattr", lambda p: list(self.store.get(str(p), {})), raising=False)
        monkeypatch.setattr(mdfb.os, "getxattr", lambda p, n: self.store[str(p)][n], raising=False)
        monkeypatch.setattr(mdfb.os, "setxattr", self.set, raising=False)
        monkeypatch.setattr(mdfb.os, "removexattr", lambda p, n: self.store[str(p)].pop(n), raising=False)

    def set(self, p, n, v):
        if self.fail_set:
            raise OSError("no ACL support")
        self.store.setdefault(str(p), {})[n] = v


def test_acl_is_copied_to_the_new_file(tmp_path, monkeypatch):
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")
    store = {str(target): {"user.other": b"x", "system.posix_acl_access": b"acl-bytes"}, str(tmp): {}}
    fake = _FakeXattrs(monkeypatch, store)
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is True
    assert store[str(tmp)] == {"system.posix_acl_access": b"acl-bytes"}

    store[str(tmp)] = {}
    fake.fail_set = True
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is False


def test_inherited_acl_is_removed_when_old_file_has_none(tmp_path, monkeypatch):
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")
    # The folder's default ACL gave the new file an extra reader.
    store = {str(target): {}, str(tmp): {"system.posix_acl_access": b"user:someone:r"}}
    _FakeXattrs(monkeypatch, store)
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is True
    assert store[str(tmp)] == {}


def test_acl_is_set_before_the_final_mode(tmp_path, monkeypatch):
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    os = mdfb.os
    os.chmod(target, 0o640)
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    store = {str(target): {"system.posix_acl_access": b"group::---,mask::r--"}, str(tmp): {}}
    fake = _FakeXattrs(monkeypatch, store)
    events = []
    real_set, real_chmod = fake.set, mdfb.os.chmod
    monkeypatch.setattr(mdfb.os, "setxattr", lambda p, n, v: (events.append("acl"), real_set(p, n, v)), raising=False)
    monkeypatch.setattr(mdfb.os, "chmod", lambda p, m: (events.append("chmod"), real_chmod(p, m)))
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is True
    assert events == ["acl", "chmod"]


def test_metadata_lookup_error_refuses_replacement(tmp_path, monkeypatch):
    import errno
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")
    real_stat = mdfb.os.stat

    def stat(p, *a, **k):
        if str(p) == str(target):
            raise OSError(errno.EIO, "I/O error")
        return real_stat(p, *a, **k)
    monkeypatch.setattr(mdfb.os, "stat", stat)
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is False
    # A config.yml that does not exist yet is fine.
    assert mdfb._copy_config_file_owner_and_mode(str(tmp_path / "missing.yml"), str(tmp)) is True


def test_unusable_filebrowser_password_is_refused_by_the_panel(client, config_file):
    _login(client)
    for bad in ("short pw", "changeme123456"):
        cfg = client.get('/api/config').get_json()["config"]
        cfg["filebrowser"]["password"] = bad
        res = client.put('/api/config', json={"config": cfg})
        assert res.status_code == 400
        assert "Filebrowser" in res.get_json()["error"]
    assert _read_config(config_file)["filebrowser"]["password"] == "fb-secret-123"


def test_acl_lookup_error_is_not_treated_as_no_acl(tmp_path, monkeypatch):
    import errno
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")

    def fail(err):
        def listxattr(p):
            raise OSError(err, "listxattr failed")
        return listxattr
    monkeypatch.setattr(mdfb.os, "listxattr", fail(errno.EIO), raising=False)
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is False
    monkeypatch.setattr(mdfb.os, "listxattr", fail(errno.EOPNOTSUPP), raising=False)
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is True


def test_retired_session_can_reach_the_login_form(app, config_file):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    _change_password(me)
    # A browser whose save reply was lost still holds the old cookie.
    lost = app.test_client()
    with lost.session_transaction() as sess:
        sess.update(old_cookie)
    res = lost.get('/login')
    assert res.status_code == 200
    assert lost.post('/login', json={"username": USERNAME, "password": "a brand new password"}).status_code == 200
    assert lost.get('/api/stats').status_code == 200
    # A valid session still skips the form.
    assert me.get('/login').status_code == 302


# Ninth CodeRabbit review


def test_ordinary_responses_do_not_resend_the_session_cookie(client):
    _login(client)
    res = client.get('/api/stats')
    assert res.status_code == 200
    assert not _sets_session_cookie(res)


@pytest.mark.skipif(not hasattr(__import__("os"), "geteuid") or __import__("os").geteuid() != 0,
                    reason="needs root to give the temporary file another owner")
def test_temp_file_owner_is_repaired(tmp_path):
    import os
    target = tmp_path / "config.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    tmp = tmp_path / "new.tmp"
    tmp.write_text("a: 2\n", encoding="utf-8")
    os.chown(tmp, 65534, 65534)  # e.g. a folder with a set-group-id bit or another default owner
    assert mdfb._copy_config_file_owner_and_mode(str(target), str(tmp)) is True
    st, tst = os.stat(target), os.stat(tmp)
    assert (tst.st_uid, tst.st_gid) == (st.st_uid, st.st_gid)


def test_enabling_filebrowser_with_unusable_stored_password_is_refused(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["filebrowser"]["password"] = "changeme123456"
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["filebrowser"]["enabled"] = True
    res = client.put('/api/config', json={"config": cfg})
    assert res.status_code == 400
    assert "Filebrowser" in res.get_json()["error"]
    # Saving other settings while Filebrowser stays off still works.
    cfg["filebrowser"]["enabled"] = False
    assert client.put('/api/config', json={"config": cfg}).status_code == 200


def test_filebrowser_startup_does_not_mix_in_panel_changes():
    snapshot = {"username": "", "password": "", "state_dir": ""}
    # The folder this start filled in itself, and the default user name.
    assert mdfb._filebrowser_account_unchanged({"username": "admin", "state_dir": "/srv/fb"}, snapshot, "/srv/fb")
    # A folder saved from the panel while this start waited is not ours.
    assert not mdfb._filebrowser_account_unchanged({"username": "admin", "state_dir": "/srv/other"}, snapshot, "/srv/fb")
    assert not mdfb._filebrowser_account_unchanged({"username": "bob", "state_dir": "/srv/fb"}, snapshot, "/srv/fb")
    # The panel saved another password or folder while startup waited.
    assert not mdfb._filebrowser_account_unchanged(
        {"username": "admin", "password": "panel password 1", "state_dir": "/srv/fb"}, snapshot)
    snapshot_dir = {"username": "admin", "password": "", "state_dir": "/srv/a"}
    assert not mdfb._filebrowser_account_unchanged({"username": "admin", "state_dir": "/srv/b"}, snapshot_dir)


# Tenth CodeRabbit review


def test_filebrowser_enabled_by_default_is_checked_too(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["filebrowser"]["password"] = "changeme123456"
    cfg_on_disk["filebrowser"].pop("enabled", None)
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["filebrowser"].pop("enabled", None)
    assert client.put('/api/config', json={"config": cfg}).status_code == 400


def test_short_plain_password_in_config_is_not_used(config_file):
    _write_config(config_file, username="admin", password="short")
    client = _create_webpanel_app().test_client()
    assert _login(client, "admin", "short").status_code == 503


def test_filebrowser_start_stops_when_panel_changed_the_account(config_file, monkeypatch):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["filebrowser"].update({"username": "admin", "password": "panel password 12", "state_dir": "/srv/new"})
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    snapshot = {"username": "admin", "password": "", "state_dir": ""}
    assert mdfb._filebrowser_superseded(snapshot, "/srv/old") is True
    assert mdfb._filebrowser_superseded(dict(cfg_on_disk["filebrowser"]), "/srv/new") is False


# Eleventh CodeRabbit review


@pytest.mark.parametrize("body", [[], "text", 5, {"username": ["a"], "password": "x"}, {"username": "a", "password": 7}])
def test_login_with_wrong_body_types_is_refused(client, body):
    assert client.post('/login', json=body).status_code == 400


def test_login_form_still_works(client):
    res = client.post('/login', data={"username": USERNAME, "password": PASSWORD})
    assert res.status_code in (200, 302, 303)
    assert client.get('/api/stats').status_code == 200


@pytest.mark.parametrize("body", [[], "text", 5])
def test_config_save_with_wrong_body_type_is_refused(client, body):
    _login(client)
    assert client.put('/api/config', json=body).status_code == 400


def _lock_out_from(client, addr, forwarded=None):
    headers = {"X-Forwarded-For": forwarded} if forwarded else {}
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES):
        client.post('/login', json={"username": USERNAME, "password": "wrong"},
                    environ_base={"REMOTE_ADDR": addr}, headers=headers)


def test_forwarded_header_is_ignored_without_trusted_proxy(client):
    _lock_out_from(client, "10.0.0.9", forwarded="1.1.1.1")
    res = client.post('/login', json={"username": USERNAME, "password": PASSWORD},
                      environ_base={"REMOTE_ADDR": "10.0.0.9"}, headers={"X-Forwarded-For": "2.2.2.2"})
    assert res.status_code == 429


def test_trusted_proxy_separates_clients_for_the_login_limit(config_file):
    cfg = _read_config(config_file)
    cfg["webpanel"]["trusted_proxies"] = 1
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f)
    client = _create_webpanel_app().test_client()
    _lock_out_from(client, "10.0.0.9", forwarded="1.1.1.1")
    blocked = client.post('/login', json={"username": USERNAME, "password": PASSWORD},
                          environ_base={"REMOTE_ADDR": "10.0.0.9"}, headers={"X-Forwarded-For": "1.1.1.1"})
    assert blocked.status_code == 429
    other = client.application.test_client()
    res = other.post('/login', json={"username": USERNAME, "password": PASSWORD},
                     environ_base={"REMOTE_ADDR": "10.0.0.9"}, headers={"X-Forwarded-For": "2.2.2.2"})
    assert res.status_code == 200


def test_running_filebrowser_with_old_example_password_allows_other_saves(client, config_file):
    cfg_on_disk = _read_config(config_file)
    cfg_on_disk["filebrowser"].update({"enabled": True, "password": "changeme123456", "credentials_initialized": True})
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg_on_disk, f)
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    assert client.put('/api/config', json={"config": cfg}).status_code == 200


def test_first_run_config_file_is_private(tmp_path):
    import os
    import stat
    old = os.umask(0o022)
    try:
        path = tmp_path / "config.yml"
        mdfb.save_config_if_missing({"src": "/src", "disks": []}, config_path=str(path))
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# Twelfth CodeRabbit review


@pytest.mark.parametrize("field", [None, False, 0, [], {}])
def test_login_with_falsey_non_text_fields_is_refused(client, field):
    assert client.post('/login', json={"username": field, "password": PASSWORD}).status_code == 400
    assert client.post('/login', json={"username": USERNAME, "password": field}).status_code == 400


def test_config_save_with_non_text_password_is_refused(client, config_file):
    _login(client)
    cfg = client.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = 12345678
    assert client.put('/api/config', json={"config": cfg}).status_code == 400
    assert _stored_secret_matches(config_file, PASSWORD)


def _fake_filebrowser_start(monkeypatch, tmp_path, config_file, answers):
    """Run start_filebrowser_docker with Docker replaced; returns the docker calls."""
    import os
    calls = []
    mount = tmp_path / "mnt"
    mount.mkdir()
    monkeypatch.setattr(os.path, "ismount", lambda p: True)
    monkeypatch.setattr(mdfb, "_install_docker_if_missing", lambda w: (True, False, "docker"))
    monkeypatch.setattr(mdfb, "_ensure_docker_daemon_running", lambda d, w: True)
    monkeypatch.setattr(mdfb, "_selinux_enforcing", lambda: False)
    monkeypatch.setattr(mdfb.time, "sleep", lambda s: None)
    import socket
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(OSError("closed")))
    monkeypatch.setattr(mdfb, "print_and_discord", lambda msg, w: calls.append(("log", msg)))

    accounts = set()

    def fake_docker(docker_exe, args, timeout=60):
        args = [str(a) for a in args]
        calls.append(("docker", args))
        if "users" in args and "find" in args:
            return (0, "found") if args[args.index("find") + 1] in accounts else (1, "")
        if "users" in args and "add" in args:
            accounts.add(args[args.index("add") + 1])
        return 0, ""
    monkeypatch.setattr(mdfb, "_docker_run_capture", fake_docker)
    if type(answers) is not list:
        answers = answers if isinstance(answers, list) else list(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": answers.pop(0))
    fb = dict(_read_config(config_file)["filebrowser"])
    mdfb.start_filebrowser_docker(fb, str(mount), "")
    return calls


def _container_started(calls):
    return any(kind == "docker" and args[:2] == ["run", "-d"] for kind, args in calls)


def test_filebrowser_start_with_new_password_launches_container(monkeypatch, tmp_path, config_file):
    cfg = _read_config(config_file)
    cfg["filebrowser"].update({"enabled": True, "username": "admin", "password": "",
                               "state_dir": str(tmp_path / "fb"), "credentials_initialized": False,
                               "image": "filebrowser/filebrowser:v2.0.0"})
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f)
    calls = _fake_filebrowser_start(monkeypatch, tmp_path, config_file,
                                    ["a new filebrowser pw", "a new filebrowser pw"])
    assert _container_started(calls), calls
    saved = _read_config(config_file)["filebrowser"]
    assert saved["password"] == "a new filebrowser pw"
    assert saved["credentials_initialized"] is True
    # The account was created with the saved password and then found again.
    adds = [args for kind, args in calls if kind == "docker" and "users" in args and "add" in args]
    assert adds and adds[0][adds[0].index("add") + 1:adds[0].index("add") + 3] == ["admin", "a new filebrowser pw"]
    add_at = calls.index(("docker", adds[0]))
    assert any(kind == "docker" and "find" in args for kind, args in calls[add_at + 1:])
    assert any(kind == "log" and "credentials ready" in msg for kind, msg in calls)


def test_filebrowser_start_stops_when_panel_saved_during_prompt(monkeypatch, tmp_path, config_file):
    cfg = _read_config(config_file)
    cfg["filebrowser"].update({"enabled": True, "username": "admin", "password": "",
                               "state_dir": str(tmp_path / "fb"), "credentials_initialized": False,
                               "image": "filebrowser/filebrowser:v2.0.0"})
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f)

    def panel_saves_then_answers():
        # The web panel saves another account while the prompt waits.
        disk = _read_config(config_file)
        disk["filebrowser"]["username"] = "bob"
        disk["filebrowser"]["password"] = "bobs password 123"
        with open(config_file, "w", encoding="utf-8") as f:
            yaml.safe_dump(disk, f)
        return "a new filebrowser pw"

    class Answers(list):
        def pop(self, i=0):
            item = super().pop(i)
            return item() if callable(item) else item

    calls = _fake_filebrowser_start(monkeypatch, tmp_path, config_file,
                                    Answers([panel_saves_then_answers, "a new filebrowser pw"]))
    assert not _container_started(calls)
    assert _read_config(config_file)["filebrowser"]["username"] == "bob"



# Thirteenth CodeRabbit review


def test_logout_needs_a_json_post(client):
    _login(client)
    assert client.get('/logout').status_code == 405
    assert client.post('/logout', data={}).status_code == 400
    assert client.get('/api/stats').status_code == 200
    assert client.post('/logout', json={}).status_code == 200
    assert client.get('/api/stats').status_code == 401


def test_session_cookie_is_same_site_lax(client):
    res = _login(client)
    cookie = res.headers.get("Set-Cookie", "")
    assert "SameSite=Lax" in cookie


# Fourteenth CodeRabbit review


def test_cross_site_login_is_refused_without_counting(client):
    for _ in range(mdfb.WEBPANEL_LOGIN_MAX_FAILURES + 2):
        res = client.post('/login', json={"username": USERNAME, "password": "wrong"},
                          headers={"Sec-Fetch-Site": "cross-site"})
        assert res.status_code == 403
    # Not locked out: the panel's own login still works.
    res = client.post('/login', json={"username": USERNAME, "password": PASSWORD},
                      headers={"Sec-Fetch-Site": "same-origin"})
    assert res.status_code == 200


# Logout with a cookie from before a password change follows the
# replacement only within 60 seconds of the change.


def _rotate_and_copy_old_cookie(app):
    me = app.test_client()
    _login(me)
    with me.session_transaction() as sess:
        old_cookie = dict(sess)
    cfg = me.get('/api/config').get_json()["config"]
    cfg["webpanel"]["password"] = "a brand new password"
    assert me.put('/api/config', json={"config": cfg}).status_code == 200
    stale = app.test_client()
    with stale.session_transaction() as sess:
        sess.update(old_cookie)
    return me, stale


def _seconds_later(monkeypatch, seconds):
    real = time.monotonic
    monkeypatch.setattr(mdfb.time, "monotonic", lambda: real() + seconds)


def test_old_cookie_logout_within_window_ends_replacement(app, config_file, monkeypatch):
    me, stale = _rotate_and_copy_old_cookie(app)
    _seconds_later(monkeypatch, 59)
    assert stale.post('/logout', json={}).status_code == 200
    assert me.get('/api/stats').status_code == 401


def test_old_cookie_logout_after_window_is_refused_and_keeps_cookie(app, config_file, monkeypatch):
    me, stale = _rotate_and_copy_old_cookie(app)
    _seconds_later(monkeypatch, 61)
    res = stale.post('/logout', json={})
    assert res.status_code == 409
    # The response must not delete or replace the browser's current cookie.
    assert "Set-Cookie" not in res.headers
    assert me.get('/api/stats').status_code == 200
    # Asked again, the marker is still there.
    assert stale.post('/logout', json={}).status_code == 409
    assert me.get('/api/stats').status_code == 200


# A login whose password check overlaps a change of the login settings, and
# logging in again in the same browser.


def test_login_refused_when_settings_change_during_password_check(app, client, config_file, monkeypatch):
    real_check = mdfb.check_password_hash

    def check_then_change(stored, password):
        ok = real_check(stored, password)
        cfg = _read_config(config_file)
        cfg["webpanel"]["username"] = "someone-else"
        with open(config_file, "w") as f:
            yaml.safe_dump(cfg, f)
        return ok

    monkeypatch.setattr(mdfb, "check_password_hash", check_then_change)
    res = client.post('/login', json={"username": USERNAME, "password": PASSWORD})
    assert res.status_code == 409
    assert client.get('/api/stats').status_code == 401


def test_logout_with_cookie_from_before_relogin_ends_new_login(app):
    browser = app.test_client()
    _login(browser)
    with browser.session_transaction() as sess:
        old_cookie = dict(sess)
    assert _login(browser).status_code == 200  # logged in again in the same browser
    assert browser.get('/api/stats').status_code == 200
    late_logout = app.test_client()
    with late_logout.session_transaction() as sess:
        sess.update(old_cookie)
    assert late_logout.post('/logout', json={}).status_code == 200
    assert browser.get('/api/stats').status_code == 401


def test_rotation_sweeps_expired_markers(app, monkeypatch):
    clock = [time.time()]
    monkeypatch.setattr(mdfb.time, "time", lambda: clock[0])
    browser = app.test_client()
    _login(browser)
    with browser.session_transaction() as sess:
        first_sid = sess["sid"]
    clock[0] += 10
    _login(browser)  # logged in again: a marker for the first session id
    rotated = _find_closure_dict(app.view_functions['login_page'], first_sid)
    assert rotated is not None
    clock[0] += 1000
    other = app.test_client()
    _login(other)
    clock[0] += 1000  # the marker has expired, the other session has not
    assert _login(other).status_code == 200  # rotates, and sweeps
    assert first_sid not in rotated
