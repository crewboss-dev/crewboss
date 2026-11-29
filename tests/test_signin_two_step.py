"""Two-step sign-in (task #991): the name + password first, then the passkey, the authenticator code or a recovery code; the
transitional passkey-only path for an account with no password; enrolment with a second factor and downloaded recovery codes; the rule
that the last second factor can't be removed. The older sign-in tests (helpers, rate limits, step-up) are in tests/test_local_auth.py."""
import json
import re

import pytest

from app import config, local_auth as la, web_auth
from app.db import get_cursor
from tests.test_local_auth import (  # noqa: F401  (fixtures + helpers)
    HOST, PW, SoftKey, _b64u, _code, _codes, _finish, _flow_cookie_name, _make_mfa, _make_user, _password_signin, _passkey_first,
    _passkey_signin, _at_step2, _step1, _tc, _temp, local, lc, owner, signed, _totp_clock,
)


def _passkey_only(owner_id):
    """The live owner's account before #991: a passkey, NO password, no authenticator. Returns the key."""
    key = SoftKey()
    options_json, challenge = la.registration_options(la.get_user(owner_id))
    assert la.verify_registration(owner_id, key.create(options_json), challenge, "")
    la.clear_password(owner_id)
    return key


# --- step 1 ------------------------------------------------------------------------------------------------------------------------

def test_the_old_passwordless_and_identifier_routes_are_gone(signed):
    c = _tc(signed["client"].app)
    for method, path in (("POST", "/auth/login/identify"), ("GET", "/auth/login/id"), ("POST", "/auth/login/id/password"),
                         ("POST", "/auth/login/id/recovery"), ("POST", "/auth/login/id/passkey/options"),
                         ("POST", "/auth/login/id/passkey/verify")):
        assert c.request(method, path, follow_redirects=False).status_code in (404, 405), path


def test_a_passkey_alone_is_never_a_way_in(signed):
    """With discoverable credentials and no password there is no route that signs a person in from a passkey assertion alone."""
    c = _tc(signed["client"].app)
    for path in ("/auth/login/2/passkey/options", "/auth/login/2/passkey/verify"):
        r = c.post(path, json={})
        assert r.status_code == 401, path                                   # no password-ok state: nothing to continue
    assert web_auth.session_cookie_name() not in c.cookies


def test_a_right_password_goes_to_step_two_with_a_flow_cookie_and_no_session(signed):
    c = _tc(signed["client"].app)
    r = _step1(c, "owner", PW)
    assert r.status_code == 303 and r.headers["location"] == "/auth/login/2"
    assert _flow_cookie_name() in c.cookies and web_auth.session_cookie_name() not in c.cookies
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT kind, user_id, expires_at < now() + interval '5 minutes 5 seconds' AS short FROM auth_flows ORDER BY expires_at DESC LIMIT 1")
        row = cur.fetchone()
    assert row["kind"] == "login2" and row["user_id"] == signed["id"] and row["short"]          # about five minutes


def test_the_password_ok_state_reaches_nothing_but_step_two(signed):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    for path in ("/", "/account/security", "/account/preferences", "/auth/enrol"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 302 and "/auth/login" in r.headers["location"] or r.headers["location"] == "/auth/login", path
    assert c.get("/api/projects").status_code == 401
    assert c.post("/account/security/reauth", data={"code": "123456"}, follow_redirects=False).status_code in (302, 401)
    assert c.post("/auth/enrol/codes").status_code == 401
    assert c.get("/auth/login/2").status_code == 200                                              # step 2 itself


def test_the_password_ok_state_is_bound_to_this_browser(signed):
    a, b = _tc(signed["client"].app), _tc(signed["client"].app)
    _step1(a, "owner", PW)
    assert b.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"
    assert b.post("/auth/login/2/code", data={"code": _code(signed["id"])}, follow_redirects=False).headers["location"] == "/auth/login"
    assert b.post("/auth/login/2/recovery", data={"code": signed["codes"][0]}, follow_redirects=False).headers["location"] == "/auth/login"
    assert b.post("/auth/login/2/passkey/options").status_code == 401
    assert la.recovery_codes_left(signed["id"]) == 10                                              # nothing was spent
    token = a.cookies.get(_flow_cookie_name())
    b.cookies.set(_flow_cookie_name(), "x" * 43)                                                  # a guessed token
    assert b.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"
    assert token and la.peek_flow(token, "login2")


def test_the_password_ok_state_expires(signed):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    with get_cursor() as cur:
        cur.execute("UPDATE auth_flows SET expires_at = now() - interval '1 second' WHERE kind = 'login2'")
    assert c.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"
    assert c.post("/auth/login/2/code", data={"code": _code(signed["id"])}, follow_redirects=False).headers["location"] == "/auth/login"
    assert c.post("/auth/login/2/passkey/options").status_code == 401
    assert web_auth.session_cookie_name() not in c.cookies


def test_a_disabled_person_cannot_finish_step_two(signed):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    with get_cursor() as cur:
        cur.execute("UPDATE users SET disabled_at = now() WHERE id = %s", (signed["id"],))
    assert c.post("/auth/login/2/code", data={"code": _code(signed["id"])}, follow_redirects=False).headers["location"] == "/auth/login"


def test_a_temporary_password_at_step_one_still_opens_the_restricted_session(lc, owner):
    r = _temp(lc, owner["temp"])
    assert r.status_code == 303 and r.headers["location"] == "/auth/enrol"
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT enrol_kind, enrol_stage FROM web_sessions WHERE enrolment_only")
        assert cur.fetchall() == [{"enrol_kind": "password", "enrol_stage": "password"}]


# --- step 2: which methods the page offers ------------------------------------------------------------------------------------------

def test_step_two_with_a_passkey_starts_it_and_the_other_methods_sit_behind_a_link(signed):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    page = c.get("/auth/login/2").text
    assert re.search(r'<button[^>]*data-passkey="authenticate"[^>]*data-auto', page) and ">Try again<" in page
    assert page.index("data-second-passkey") < page.index("<details") < page.index("data-code-form") < page.index("data-recovery-form")
    assert "Use another method" in page and page.count("btn-primary") == 1


def test_step_two_without_a_passkey_asks_for_the_code_and_the_recovery_code_is_the_other_method(lc, owner):
    _make_mfa(owner["id"])
    _step1(lc, "owner", PW)
    page = lc.get("/auth/login/2").text
    assert "data-passkey=" not in page and "<script src" not in page.split("</main>")[1] or "passkey.js" not in page
    assert page.index("data-code-form") < page.index("<details") < page.index("data-recovery-form")
    assert "Use another method" in page and page.count("btn-primary") == 1


def test_step_two_when_passkeys_do_not_work_here_falls_back_to_the_code(signed, monkeypatch):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    page = c.get("/auth/login/2").text
    assert "data-passkey=" not in page and "data-code-form" in page and "Use another method" in page
    assert c.post("/auth/login/2/passkey/options").status_code == 403


def test_a_passkey_only_second_factor_where_passkeys_do_not_work_offers_only_the_recovery_code(lc, owner, monkeypatch):
    key = SoftKey()
    options_json, challenge = la.registration_options(la.get_user(owner["id"]))
    la.verify_registration(owner["id"], key.create(options_json), challenge, "")
    la.set_chosen_password(owner["id"], PW)
    c = _tc(lc.app)
    _step1(c, "owner", PW)
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    page = c.get("/auth/login/2").text
    assert "data-passkey-unavailable" in page and "data-recovery-form" in page and "data-code-form" not in page


# --- step 2: the code, the lock streak, the recovery code -----------------------------------------------------------------------------

def test_the_code_signs_in_exactly_as_before(signed):
    uid = signed["id"]
    c = _tc(signed["client"].app)
    r = _password_signin(c, uid)
    assert r.status_code == 303 and r.headers["location"] == "/"
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith(web_auth.session_cookie_name() + "="))
    assert "HttpOnly" in header and "Secure" in header
    assert c.get("/", follow_redirects=False).status_code == 200
    assert c.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"        # the password-ok state is spent
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT amr FROM web_sessions WHERE user_id = %s AND NOT enrolment_only ORDER BY id DESC LIMIT 1", (uid,))
        assert cur.fetchone()["amr"] == ["pwd", "otp"]


def test_a_sign_in_tells_the_front_door_and_logs_a_line(signed, monkeypatch, caplog):
    told = []
    monkeypatch.setattr(la, "note_signin_ip", lambda ip, ok: told.append(ok))
    with caplog.at_level("INFO", logger="crewboss.web_auth"):
        assert _password_signin(_tc(signed["client"].app), signed["id"]).status_code == 303
    assert told[-1] is True and any("sign-in: owner (password + authenticator)" in m for m in caplog.messages)


def test_wrong_codes_and_wrong_passkeys_both_count_toward_the_lock_streak(signed):
    uid = signed["id"]
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    assert c.post("/auth/login/2/code", data={"code": "000000"}).status_code == 401
    assert la.get_user(uid)["totp_fail_streak"] == 1
    o = c.post("/auth/login/2/passkey/options")
    bad = SoftKey().get(o.text, uid, count=3)
    assert c.post("/auth/login/2/passkey/verify", json=bad).status_code == 401
    assert la.get_user(uid)["totp_fail_streak"] == 2
    assert c.post("/auth/login/2/recovery", data={"code": "aaaa-bbbb-cccc-dddd"}).status_code == 401
    assert la.get_user(uid)["totp_fail_streak"] == 2                  # a wrong recovery code is rate-limited but isn't a code guess
    with get_cursor() as cur:
        cur.execute("UPDATE users SET totp_fail_streak = 10, totp_fail_at = now() WHERE id = %s", (uid,))
    c2 = _tc(signed["client"].app)
    _step1(c2, "owner", PW)
    assert c2.post("/auth/login/2/passkey/options").status_code == 429                              # the lock holds for passkeys too
    assert "Too many wrong codes" in c2.post("/auth/login/2/code", data={"code": _code(uid)}).text
    r = c2.post("/auth/login/2/recovery", data={"code": signed["codes"][0]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/enrol"                         # a recovery code works through the lock


def test_the_step_two_failure_pages_use_the_same_words(signed):
    c = _tc(signed["client"].app)
    _step1(c, "owner", PW)
    a = c.post("/auth/login/2/code", data={"code": "000000"})
    b = c.post("/auth/login/2/code", data={"code": "111111"})
    assert a.status_code == b.status_code == 401 and "That code didn" in a.text and a.text == b.text


# --- recovery code -> a new second factor -> new codes -------------------------------------------------------------------------------

def _recovered(signed):
    c = signed["second"]
    assert _step1(c, "owner", PW).headers["location"] == "/auth/login/2"
    r = c.post("/auth/login/2/recovery", data={"code": signed["codes"][0]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/enrol"
    return c


def test_a_recovery_code_opens_a_session_that_only_reaches_the_new_second_factor(signed):
    c = _recovered(signed)
    for path in ("/", "/account/security", "/api/projects"):
        assert c.get(path, follow_redirects=False).status_code in (302, 401), path
    page = c.get("/auth/enrol").text
    assert 'data-passkey="register"' in page and "Use an authenticator app instead" in page          # a passkey first
    assert c.post("/auth/enrol/codes").status_code == 409                                              # no new factor, no codes
    assert c.post("/auth/enrol/complete", data={"saved": "on"}).status_code == 409


def test_a_recovery_session_can_add_a_passkey_and_that_replaces_the_lost_authenticator(signed):
    uid = signed["id"]
    c = _recovered(signed)
    o = c.post("/auth/enrol/factor/passkey/options")
    assert o.status_code == 200
    new_key = SoftKey()
    r = c.post("/auth/enrol/factor/passkey/verify", json={"credential": new_key.create(o.text), "name": "x"})
    assert r.status_code == 200 and r.json()["redirect"] == "/auth/enrol"
    u = la.get_user(uid)
    assert la.passkey_count(uid) == 1 and u["totp_confirmed_at"] is None                   # the lost phone's app AND the older passkey are gone
    codes, r = _finish(c)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert c.get("/", follow_redirects=False).status_code == 200
    assert la.recovery_codes_left(uid) == 10 and not set(codes) & set(signed["codes"])


def test_enrolment_offers_the_authenticator_only_where_passkeys_do_not_work(lc, owner, monkeypatch):
    _temp(lc, owner["temp"])
    assert lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW}, follow_redirects=False).status_code == 303
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    page = lc.get("/auth/enrol").text
    assert "data-totp-qr" in page and "data-passkey=" not in page and "Use an authenticator app instead" not in page
    assert lc.post("/auth/enrol/factor/passkey/options").status_code == 403


def test_enrolment_with_a_passkey_as_the_second_factor_then_codes(lc, owner):
    uid = owner["id"]
    _temp(lc, owner["temp"])
    assert "Choose a password" in lc.get("/auth/enrol").text
    assert lc.post("/auth/enrol/factor/passkey/options").status_code in (303, 409)                       # not at this stage yet
    lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW})
    key = SoftKey()
    o = lc.post("/auth/enrol/factor/passkey/options")
    assert o.status_code == 200 and json.loads(o.text)["authenticatorSelection"]["userVerification"] == "required"
    assert lc.post("/auth/enrol/factor/passkey/verify", json={"credential": SoftKey().create(o.text, origin="https://evil.example")}).status_code == 400
    o = lc.post("/auth/enrol/factor/passkey/options")
    assert lc.post("/auth/enrol/factor/passkey/verify", json={"credential": key.create(o.text), "name": "x"}).status_code == 200
    assert la.can_sign_in(la.get_user(uid)) and la.get_user(uid)["totp_confirmed_at"] is None
    assert lc.get("/", follow_redirects=False).headers["location"] == "/auth/enrol"                      # still restricted: codes next
    codes, r = _finish(lc)
    assert r.status_code == 303 and len(codes) == 10
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT amr FROM web_sessions WHERE user_id = %s AND NOT enrolment_only", (uid,))
        assert cur.fetchone()["amr"] == ["pwd", "hwk", "user"]
    assert _passkey_signin(_tc(lc.app), key, uid).status_code == 200                                        # and it signs in at step 2


def test_the_recovery_codes_page_makes_download_the_primary_action_and_the_server_needs_the_tick(lc, owner):
    from tests.test_local_auth import _mfa_enrol  # noqa: F401
    _temp(lc, owner["temp"])
    lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW})
    lc.get("/auth/enrol?m=app")
    lc.post("/auth/enrol/totp", data={"code": _code(owner["id"], pending=True)})
    page = lc.post("/auth/enrol/codes").text
    codes = _codes(page)
    link = re.search(r'<a[^>]*data-codes-download[^>]*>', page).group(0)
    assert "btn-primary" in link and 'download="recovery-codes.txt"' in link and link.index("download=") and "data:text/plain" in link
    from urllib.parse import unquote
    body = unquote(re.search(r'href="data:text/plain;charset=utf-8,([^"]*)"', link).group(1))
    assert all(c in body for c in codes)                                                                   # the file holds every code
    assert re.search(r"<button[^>]*data-codes-continue[^>]*disabled", page) and "btn-primary" not in re.search(r"<button[^>]*data-codes-continue[^>]*>", page).group(0)
    assert lc.post("/auth/enrol/complete", data={}).status_code == 400                                       # the explicit confirmation is required
    assert lc.post("/auth/enrol/complete", data={"saved": "on"}, follow_redirects=False).status_code == 303
    js = open("app/static/js/recovery-codes.js", encoding="utf-8").read()
    assert "disabled" in js and "data-codes-download" in js and "clipboard" in js


def test_enrolment_cannot_finish_without_codes_made_in_this_session(lc, owner):
    _temp(lc, owner["temp"])
    lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW})
    lc.get("/auth/enrol?m=app")
    lc.post("/auth/enrol/totp", data={"code": _code(owner["id"], pending=True)})
    assert lc.post("/auth/enrol/complete", data={"saved": "on"}).status_code == 400
    assert lc.get("/", follow_redirects=False).headers["location"] == "/auth/enrol"


def test_a_recovery_session_begun_before_this_change_is_ended_not_trusted(signed):
    c = signed["second"]
    _step1(c, "owner", PW)
    c.post("/auth/login/2/recovery", data={"code": signed["codes"][0]})
    with get_cursor() as cur:
        cur.execute("UPDATE web_sessions SET enrol_stage = 'password' WHERE enrolment_only")        # what an old (type-the-password) session looked like
    assert c.get("/auth/enrol", follow_redirects=False).headers["location"] == "/auth/login"
    assert c.get("/auth/enrol", follow_redirects=False).headers["location"] == "/auth/login"


# --- the transitional passkey-only path ---------------------------------------------------------------------------------------------------

def _transition(c, key, uid, identifier="owner"):
    r = _passkey_first(c, identifier)
    assert r.status_code == 303 and r.headers["location"] == "/auth/login/passkey-first", r.text
    o = c.post("/auth/login/passkey-first/options")
    assert o.status_code == 200, o.text
    return o, c.post("/auth/login/passkey-first/verify", json=key.get(o.text, uid))


def test_a_person_with_a_passkey_and_no_password_chooses_a_password_and_is_then_in(lc, owner):
    uid = owner["id"]
    key = _passkey_only(uid)
    assert _step1(lc, "owner", PW).status_code == 401                                              # no password: the generic failure
    o, r = _transition(lc, key, uid)
    assert r.status_code == 200 and r.json()["redirect"] == "/auth/enrol"
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT enrol_kind, enrol_stage, amr FROM web_sessions WHERE enrolment_only")
        assert cur.fetchall() == [{"enrol_kind": "passkey", "enrol_stage": "password", "amr": ["pwd", "hwk", "user"]}]
    assert lc.get("/", follow_redirects=False).headers["location"] == "/auth/enrol"                  # restricted: nothing else opens
    assert lc.get("/account/security", follow_redirects=False).headers["location"] == "/auth/enrol"
    page = lc.get("/auth/enrol").text
    assert "Choose a password" in page and "Your passkey worked" in page and "data-passkey=" not in page
    assert lc.post("/auth/enrol/codes").status_code == 409 and lc.post("/auth/enrol/totp", data={"code": "123456"}, follow_redirects=False).status_code == 303
    assert "The two passwords" in lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW + "x"}).text
    assert la.get_user(uid)["password_hash"] is None
    r = lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/enrol"                         # no recovery codes yet: the codes stage comes first
    assert lc.get("/", follow_redirects=False).headers["location"] == "/auth/enrol" and "data-make-codes" in lc.get("/auth/enrol").text
    assert lc.post("/auth/enrol/complete", data={"saved": "on"}).status_code == 400
    codes, r = _finish(lc)
    assert r.status_code == 303 and len(codes) == 10
    assert lc.get("/account/security").status_code == 200
    assert la.can_sign_in(la.get_user(uid))
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT count(*) AS n FROM web_sessions WHERE enrolment_only")
        assert cur.fetchone()["n"] == 0
    assert _passkey_signin(_tc(lc.app), key, uid).status_code == 200                                 # from now on: password, then passkey
    assert _transition_refused(_tc(lc.app), key, uid)                                                  # and the path is closed to them


def _transition_refused(c, key, uid):
    _passkey_first(c)
    o = c.post("/auth/login/passkey-first/options")
    r = c.post("/auth/login/passkey-first/verify", json=key.get(o.text, uid))
    return r.status_code == 401 and r.json() == {"error": "That passkey didn't work."} and web_auth.session_cookie_name() not in c.cookies


def test_an_account_that_has_a_password_can_never_use_the_transitional_path(lc, owner):
    key = _passkey_only(owner["id"])
    la.set_chosen_password(owner["id"], PW)
    assert _transition_refused(lc, key, owner["id"])
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT count(*) AS n FROM web_sessions")
        assert cur.fetchone()["n"] == 0
    # a password set between the options and the verify also closes it
    c = _tc(lc.app)
    with get_cursor() as cur:
        cur.execute("UPDATE users SET password_hash = NULL WHERE id = %s", (owner["id"],))
    _passkey_first(c)
    o = c.post("/auth/login/passkey-first/options")
    la.set_chosen_password(owner["id"], PW)
    assert c.post("/auth/login/passkey-first/verify", json=key.get(o.text, owner["id"])).status_code == 401


def test_a_temporary_password_account_cannot_use_the_transitional_path(lc, owner):
    key = _passkey_only(owner["id"])
    with get_cursor() as cur:
        la.set_temp_password(cur, owner["id"])
    assert _transition_refused(lc, key, owner["id"])


def test_the_transitional_options_are_identical_for_everyone_and_name_no_credential(lc, owner):
    _passkey_only(owner["id"])
    other_uid, _ = _make_user("second-user")
    oj, ch = la.registration_options(la.get_user(other_uid))
    la.verify_registration(other_uid, SoftKey().create(oj), ch, "")
    la.clear_password(other_uid)
    with get_cursor() as cur:
        cur.execute("INSERT INTO users (oid, username, is_owner, disabled_at) VALUES ('o3', 'gone-user', false, now())")
        cur.execute("INSERT INTO users (oid, username, is_owner) VALUES ('o4', 'has-pass', false)")
    la.set_chosen_password(la.get_user_by_username("has-pass")["id"], PW)
    shapes = []
    for who in ("owner", "second-user", "gone-user", "has-pass", "nobody-at-all"):
        c = _tc(lc.app)
        _passkey_first(c, who)
        r = c.post("/auth/login/passkey-first/options")
        assert r.status_code == 200
        o = r.json()
        assert not o.get("allowCredentials") and o["userVerification"] == "required"        # discoverable: nothing about the account
        shapes.append({k: v for k, v in o.items() if k != "challenge"})
    assert all(sh == shapes[0] for sh in shapes)
    assert "decoy" not in open("app/local_auth.py", encoding="utf-8").read()
    for who in ("nobody-at-all", "gone-user"):
        c = _tc(lc.app)
        _passkey_first(c, who)
        o = c.post("/auth/login/passkey-first/options")
        r = c.post("/auth/login/passkey-first/verify", json=SoftKey().get(o.text, 1, count=2))
        assert r.status_code == 401 and r.json() == {"error": "That passkey didn't work."}


def test_the_transitional_path_refuses_another_persons_passkey(lc, owner):
    _passkey_only(owner["id"])
    other_uid, _ = _make_user("second-user")
    other_key = SoftKey()
    oj, ch = la.registration_options(la.get_user(other_uid))
    la.verify_registration(other_uid, other_key.create(oj), ch, "")
    la.clear_password(other_uid)
    c = _tc(lc.app)
    _passkey_first(c, "owner")
    o = c.post("/auth/login/passkey-first/options")
    r = c.post("/auth/login/passkey-first/verify", json=other_key.get(o.text, other_uid))
    assert r.status_code == 401 and web_auth.session_cookie_name() not in c.cookies


def test_the_transitional_link_is_always_shown_where_passkeys_work_and_never_names_anyone(lc, owner):
    page = lc.get("/auth/login").text
    assert "First time since the sign-in change?" in page and "Use your passkey" in page and "data-transition-link" in page
    failed = _step1(lc, "nobody", "wrong wrong wrong").text
    assert "First time since the sign-in change?" in failed                      # shown after a failure too, whoever it was
    assert _passkey_first(lc, "").status_code == 400


def test_the_transitional_start_is_for_passkeys_only(lc, owner, monkeypatch):
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    assert _passkey_first(lc).status_code == 403
    assert lc.get("/auth/login/passkey-first", follow_redirects=False).status_code == 403
    assert "data-transition-link" not in lc.get("/auth/login").text


def test_the_transitional_path_is_rate_limited_like_the_rest(lc, owner):
    key = _passkey_only(owner["id"])
    for _ in range(la.USER_THRESHOLD):
        c = _tc(lc.app)
        _passkey_first(c)
        o = c.post("/auth/login/passkey-first/options")
        assert c.post("/auth/login/passkey-first/verify", json=SoftKey().get(o.text, owner["id"], count=3)).status_code == 401
    c = _tc(lc.app)
    _passkey_first(c)
    assert c.post("/auth/login/passkey-first/options").status_code == 429


# --- account security: the last second factor stays -------------------------------------------------------------------------------------

def test_the_last_second_factor_cannot_be_removed_from_the_account_page(signed):
    c, uid = signed["client"], signed["id"]
    only_pk = la.list_passkeys(uid)[0]["id"]
    r = c.post("/account/security/authenticator/remove", follow_redirects=False)                  # a passkey remains: allowed
    assert r.status_code == 303 and "authenticator-removed" in r.headers["location"] and not la.has_totp(la.get_user(uid))
    r = c.post(f"/account/security/passkeys/{only_pk}/remove", follow_redirects=False)           # now the passkey is the last one
    assert r.status_code == 400 and "only second factor" in r.text and la.passkey_count(uid) == 1
    assert "disabled" in re.search(r"<button[^>]*>Remove</button>", c.get("/account/security").text).group(0) or "disabled" in c.get("/account/security").text
    _make_mfa(uid)                                                                                 # an authenticator again
    r = c.post("/account/security/authenticator/remove", follow_redirects=False)
    assert r.status_code == 303 and la.passkey_count(uid) == 1


def test_the_authenticator_cannot_be_removed_when_it_is_the_last(lc, owner):
    _make_mfa(owner["id"])
    assert not la.remove_totp(owner["id"]) and la.has_totp(la.get_user(owner["id"]))


def test_removing_the_authenticator_needs_the_fresh_confirmation(signed):
    c = signed["client"]
    with get_cursor() as cur:
        cur.execute("UPDATE web_sessions SET second_factor_at = now() - interval '6 minutes'")
    assert c.post("/account/security/authenticator/remove").status_code == 403
    assert la.has_totp(la.get_user(signed["id"]))


def test_the_account_page_talks_about_second_steps_not_passwordless(signed):
    page = signed["client"].get("/account/security").text
    assert "Passwordless" not in page and "passwordless" not in page and "second step" in page


def test_after_the_passkey_transition_an_account_with_recovery_codes_goes_straight_in_with_a_notice(lc, owner):
    uid = owner["id"]
    key = _passkey_only(uid)
    la.new_recovery_codes(uid)
    _transition(lc, key, uid)
    r = lc.post("/auth/enrol/password", data={"password": PW, "confirm": PW}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account/security?notice=transition-done"
    assert lc.get("/account/security").status_code == 200


# --- review fixes (#991) ---------------------------------------------------------------------------------------------------------------

def _recovery_enrol_with(signed, how):
    uid = signed["id"]
    c = _recovered(signed)
    if how == "passkey":
        o = c.post("/auth/enrol/factor/passkey/options")
        assert c.post("/auth/enrol/factor/passkey/verify", json={"credential": SoftKey().create(o.text), "name": "x"}).status_code == 200
    else:
        c.get("/auth/enrol?m=app")
        assert c.post("/auth/enrol/totp", data={"code": _code(uid, pending=True)}, follow_redirects=False).status_code == 303
    r = c.post("/auth/enrol/codes")
    assert "Your old passkeys and authenticator app were removed." in r.text
    return c


@pytest.mark.parametrize("how", ["app", "passkey"])
def test_a_recovery_enrolment_retires_every_other_second_factor(signed, how):
    uid = signed["id"]
    old_secret = la.get_user(uid)["totp_secret_enc"]
    _recovery_enrol_with(signed, how)
    u = la.get_user(uid)
    if how == "app":
        assert la.passkey_count(uid) == 0 and u["totp_secret_enc"] != old_secret and la.has_totp(u)
    else:
        assert la.passkey_count(uid) == 1 and not la.has_totp(u)
    c, o = _at_step2(signed)                                   # step 1 still passes; the OLD passkey no longer does anything
    if how == "app":
        assert o.status_code == 404
        assert c.post("/auth/login/2/passkey/verify", json=signed["key"].get("{\"challenge\": \"AAAA\"}", uid)).status_code == 401
    else:
        old = signed["key"].get(o.text, uid)
        assert c.post("/auth/login/2/passkey/verify", json=old).status_code == 401
        assert not la.has_totp(la.get_user(uid))


def test_a_recovery_session_of_an_ordinary_signin_keeps_nothing_else_it_did_not_confirm(signed):
    """A recovery session that never confirms a new factor retires nothing (the old ones stay until the new one is live)."""
    c = _recovered(signed)
    assert la.passkey_count(signed["id"]) == 1 and la.has_totp(la.get_user(signed["id"]))


def test_the_last_factor_guard_counts_only_what_works_here(lc, owner, monkeypatch):
    uid = owner["id"]
    key = SoftKey()
    oj, ch = la.registration_options(la.get_user(uid))
    assert la.verify_registration(uid, key.create(oj), ch, "")
    _make_mfa(uid)
    pk = la.list_passkeys(uid)[0]["id"]
    from types import SimpleNamespace
    req = SimpleNamespace(headers={"host": HOST}, client=SimpleNamespace(host="127.0.0.1"), url=SimpleNamespace(hostname=HOST))
    # the LAN case: passkeys are off, so the passkey is no second factor HERE and the app must stay
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    assert not la.remove_totp(uid, req) and la.has_totp(la.get_user(uid))
    assert la.remove_passkey(uid, pk, req)                      # removing an unusable passkey is fine: the app remains
    # a passkey made under another RP ID is no factor either
    monkeypatch.setattr(la, "passkeys_available", lambda request: True)
    monkeypatch.setattr(la, "rp_id_for", lambda request: HOST)
    oj, ch = la.registration_options(la.get_user(uid))
    la.verify_registration(uid, SoftKey().create(oj), ch, "")
    with get_cursor() as cur:
        cur.execute("UPDATE webauthn_credentials SET rp_id = 'other.example.org' WHERE user_id = %s", (uid,))
    assert not la.remove_totp(uid, req)
    assert not la.has_second_factor({"id": uid, "totp_confirmed_at": None, "totp_secret_enc": None}, req)
    assert la.has_second_factor({"id": uid, "totp_confirmed_at": None, "totp_secret_enc": None})        # the sign-in pages' lenient reading
    with get_cursor() as cur:
        cur.execute("UPDATE webauthn_credentials SET rp_id = %s WHERE user_id = %s", (HOST, uid))
    assert la.remove_totp(uid, req)                              # a usable passkey now stands in for it


def test_the_account_page_refuses_to_remove_a_factor_that_is_the_only_usable_one(signed, monkeypatch):
    c, uid = signed["client"], signed["id"]
    monkeypatch.setattr(la, "passkeys_available", lambda request: False)
    r = c.post("/account/security/authenticator/remove", follow_redirects=False)
    assert r.status_code == 400 and la.has_totp(la.get_user(uid))


def test_forty_parallel_wrong_codes_on_one_flow_are_judged_at_most_the_cap(signed, lc):
    import threading
    uid = signed["id"]
    a = _tc(lc.app)
    _step1(a, "owner", PW)
    token = a.cookies.get(_flow_cookie_name())
    outcomes = []

    def go(i):
        c = _tc(lc.app, peer="198.51.100.%d" % (i + 1))
        c.cookies.set(_flow_cookie_name(), token)
        r = c.post("/auth/login/2/code", data={"code": "000000"}, follow_redirects=False)
        outcomes.append("judged" if "That code didn" in r.text else str(r.status_code))
    threads = [threading.Thread(target=go, args=(i,)) for i in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert outcomes.count("judged") <= la.FLOW_MAX_ATTEMPTS, outcomes
    assert la.get_user(uid)["totp_fail_streak"] <= la.FLOW_MAX_ATTEMPTS
    assert la.peek_flow(token, "login2") is None                 # the flow ended at its cap


def test_junk_passkey_bodies_count_like_real_guesses(signed):
    c, o = _at_step2(signed)
    for _ in range(la.FLOW_MAX_ATTEMPTS):
        assert c.post("/auth/login/2/passkey/verify", json={"junk": 1}).status_code == 401
    assert c.post("/auth/login/2/passkey/verify", json={"junk": 1}).status_code == 401
    assert la.get_user(signed["id"])["totp_fail_streak"] == la.FLOW_MAX_ATTEMPTS         # no more than the cap was ever counted


def test_a_password_change_or_a_reset_ends_open_step_two_states(signed):
    uid = signed["id"]
    a = _tc(signed["client"].app)
    _step1(a, "owner", PW)
    assert a.get("/auth/login/2", follow_redirects=False).status_code == 200
    la.set_chosen_password(uid, "a brand new long password")
    assert a.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"
    assert a.post("/auth/login/2/code", data={"code": _code(uid)}, follow_redirects=False).headers["location"] == "/auth/login"
    b = _tc(signed["client"].app)
    _step1(b, "owner", "a brand new long password")
    with get_cursor() as cur:
        la.reset_signin_in(cur, uid)
    assert b.get("/auth/login/2", follow_redirects=False).headers["location"] == "/auth/login"


def test_thirty_successful_sign_ins_from_one_address_are_never_refused(signed):
    app = signed["client"].app
    for i in range(30):
        r = _password_signin(_tc(app), signed["id"])
        assert r.status_code == 303, (i, r.status_code)
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT count(*) AS n FROM login_attempts")
        assert cur.fetchone()["n"] == 0                       # a right answer adds nothing to the address or person counters


def test_a_successful_passkey_step_two_and_transition_add_nothing_to_the_counters(lc, owner):
    uid = owner["id"]
    key = _passkey_only(uid)
    la.set_chosen_password(uid, PW)
    for _ in range(25):
        assert _passkey_signin(_tc(lc.app), key, uid).status_code == 200
    with get_cursor(commit=False) as cur:
        cur.execute("SELECT count(*) AS n FROM login_attempts")
        assert cur.fetchone()["n"] == 0


def test_retiring_factors_and_removing_one_run_concurrently_without_hanging(signed):
    import threading
    uid = signed["id"]
    oj, ch = la.registration_options(la.get_user(uid))
    assert la.verify_registration(uid, SoftKey().create(oj), ch, "")
    ids = [p["id"] for p in la.list_passkeys(uid)]
    done = []

    def retire():
        la.retire_other_factors(uid, "passkey")
        done.append("retire")

    def remove():
        la.remove_passkey(uid, ids[0])
        done.append("remove")
    with get_cursor() as cur:
        cur.execute("ALTER ROLE CURRENT_USER SET lock_timeout = '5s'")
    try:
        threads = [threading.Thread(target=retire), threading.Thread(target=remove)] * 1
        [t.start() for t in threads]
        [t.join(30) for t in threads]
    finally:
        with get_cursor() as cur:
            cur.execute("ALTER ROLE CURRENT_USER RESET lock_timeout")
    assert sorted(done) == ["remove", "retire"] and not any(t.is_alive() for t in threads)
    assert la.passkey_count(uid) <= 1
