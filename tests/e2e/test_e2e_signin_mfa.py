"""Journeys: the real sign-in in a browser (#976, two steps since #991). Enrolment: temporary password -> choose a password -> second factor
(authenticator key and code) -> downloaded recovery codes. Sign-in: name + password, then the authenticator code; or name + password, then a
recovery code -> a new second factor. Plus the owner's Front door card and the Runners enrolment form. The other journeys fake a finished
session (the sign_in fixture); these drive the pages themselves."""
import re
import time

import pyotp
import pytest


def _code(secret, offset=0):
    return pyotp.TOTP(secret).at(time.time() + 30 * offset)


@pytest.fixture
def fresh_owner(local_signin, server):
    from app import local_auth
    from app.db import get_cursor
    with get_cursor() as cur:       # a clean slate: no owner yet, so the first sign-in is the real first run
        cur.execute("DELETE FROM web_sessions")
        cur.execute("DELETE FROM users WHERE is_owner")
    uid, temp = local_auth.create_owner("owner")
    return {"id": uid, "temp": temp}


def _step1(page, server, user, password):
    page.goto(f"{server}/auth/login")
    page.fill("[data-password-form] input[name=identifier]", user)
    page.fill("[data-password-form] input[name=password]", password)
    page.click("[data-password-form] button.btn-primary")


@pytest.fixture
def enrolled(fresh_owner):
    """The owner after a finished enrolment (password, authenticator, recovery codes), made directly: the journeys below drive the pages."""
    from app import local_auth as la
    pw = "e2e-" + str(int(time.time())) + "-long-pass"
    la.consume_temp_password(fresh_owner["id"], la.get_user(fresh_owner["id"])["password_hash"])
    la.set_chosen_password(fresh_owner["id"], pw)
    secret, _uri, _qr = la.begin_totp(la.get_user(fresh_owner["id"]))
    assert la.confirm_totp(fresh_owner["id"], _code(secret))
    return {**fresh_owner, "password": pw, "secret": secret, "codes": la.new_recovery_codes(fresh_owner["id"])}


def test_enrolment_password_then_second_factor_then_a_downloaded_set_of_recovery_codes(new_page, server, seed, fresh_owner, device, tmp_path):
    page = new_page(device)
    new_pw = "e2e-" + str(int(time.time())) + "-long-pass"
    _step1(page, server, "owner", fresh_owner["temp"])
    page.wait_for_url("**/auth/enrol")
    page.shot("choose-a-password")
    page.fill("input[name=password]", new_pw)
    page.fill("input[name=confirm]", new_pw)
    page.click("form[action='/auth/enrol/password'] button[type=submit]")
    page.wait_for_selector("[data-use-app], [data-totp-secret]")
    page.shot("second-factor")
    if page.locator("[data-use-app]").count():         # passkeys work on localhost: the passkey is offered first
        assert page.locator("[data-passkey=register]").is_visible()
        page.click("[data-use-app]")
    page.wait_for_selector("[data-totp-secret]")
    secret = re.sub(r"\s+", "", page.locator("[data-totp-secret]").text_content()).upper()
    assert len(secret) >= 16 and page.locator("[data-totp-qr]").is_visible()
    page.shot("authenticator")
    page.fill("form[action='/auth/enrol/totp'] input[name=code]", _code(secret))
    page.click("form[action='/auth/enrol/totp'] button[type=submit]")
    page.wait_for_selector("[data-make-codes]")
    page.click("[data-make-codes]")
    page.wait_for_selector("[data-codes-saved]")
    page.shot("recovery-codes-before")
    # Download is the main button; nothing can continue until the codes are downloaded or copied
    assert "btn-primary" in page.locator("[data-codes-download]").get_attribute("class")
    assert page.locator("[data-codes-saved]").is_disabled() and page.locator("[data-codes-continue]").is_disabled()
    with page.expect_download() as dl:
        page.click("[data-codes-download]")
    saved = tmp_path / "recovery-codes.txt"
    dl.value.save_as(str(saved))
    text = saved.read_text()
    shown = page.locator("[data-codes]").text_content().split()
    assert len(shown) == 10 and all(c in text for c in shown)
    assert page.locator("[data-codes-saved]").is_enabled() and page.locator("[data-codes-continue]").is_disabled()
    page.check("[data-codes-saved]")
    assert page.locator("[data-codes-continue]").is_enabled()
    page.shot("recovery-codes-after")
    page.click("[data-codes-continue]")
    page.wait_for_url(lambda u: "/auth/" not in u)
    page.wait_for_selector("#page-inner")


def test_password_then_the_authenticator_code_signs_in(new_page, server, seed, enrolled, device):
    page = new_page(device)
    _step1(page, server, "owner", enrolled["password"])
    page.wait_for_url("**/auth/login/2")
    page.wait_for_selector("[data-code-form]")
    page.shot("step-two-code")
    page.fill("[data-code-form] input[name=code]", _code(enrolled["secret"], 1))      # the next 30 s step: the enrolment's step cannot be replayed
    page.click("[data-code-form] button.btn-primary")
    page.wait_for_url(lambda u: "/auth/" not in u)
    page.wait_for_selector("#page-inner")
    # a wrong code keeps step 2 and says so; a wrong password never reaches it
    page.context.clear_cookies()
    _step1(page, server, "owner", enrolled["password"])
    page.wait_for_selector("[data-code-form]")
    page.fill("[data-code-form] input[name=code]", "000000")
    page.click("[data-code-form] button.btn-primary")
    page.wait_for_selector("[role=alert]")
    assert "/auth/login" in page.url and "didn" in page.locator("[role=alert]").first.text_content()
    page.context.clear_cookies()
    _step1(page, server, "owner", "not the password at all")
    page.wait_for_selector("[role=alert]")
    assert "Those sign-in details didn" in page.locator("[role=alert]").first.text_content()
    assert page.locator("[data-code-form]").count() == 0
    page.watch.muted = True        # the failed sign-ins answer 401, which the net would otherwise report


def test_password_then_a_recovery_code_leads_to_a_new_second_factor(new_page, server, seed, enrolled, device):
    page = new_page(device)
    _step1(page, server, "owner", enrolled["password"])
    page.wait_for_selector("[data-code-form]")
    page.click("[data-another-method] summary")
    page.wait_for_selector("[data-recovery-form] input[name=code]", state="visible")
    page.shot("step-two-recovery")
    page.fill("[data-recovery-form] input[name=code]", enrolled["codes"][0])
    page.click("[data-recovery-form] button")
    page.wait_for_url("**/auth/enrol")
    page.wait_for_selector("[data-enrol-note]")
    assert "recovery code is used up" in page.locator("[data-enrol-note]").text_content()
    page.shot("recovery-new-second-factor")
    if page.locator("[data-use-app]").count():
        page.click("[data-use-app]")
    page.wait_for_selector("[data-totp-secret]")
    secret = re.sub(r"\s+", "", page.locator("[data-totp-secret]").text_content()).upper()
    page.fill("form[action='/auth/enrol/totp'] input[name=code]", _code(secret))
    page.click("form[action='/auth/enrol/totp'] button[type=submit]")
    page.wait_for_selector("[data-make-codes]")
    page.click("[data-make-codes]")
    page.wait_for_selector("[data-codes-saved]")
    with page.expect_download():
        page.click("[data-codes-download]")
    page.check("[data-codes-saved]")
    page.click("[data-codes-continue]")
    page.wait_for_url(lambda u: "/auth/" not in u)
    page.wait_for_selector("#page-inner")


def test_the_front_door_card_and_the_runners_enrolment_form_load_for_the_owner(new_page, server, seed, sign_in, device):
    page = new_page(device)
    sign_in(page)
    page.goto(f"{server}/admin/front-door")
    page.wait_for_selector("[data-front-door]")
    assert page.locator("[data-front-door]").is_visible()
    assert "Front door" in page.locator("h1").first.text_content()
    page.shot("front-door-card")
    page.goto(f"{server}/runners")
    page.wait_for_selector("form[action$='/runners/codes']")
    assert re.search(r"/machines(\?|$)", page.url), page.url
    page.shot("runners-enrolment")


def test_step_two_with_a_passkey_and_the_transition_page_are_shown(new_page, server, seed, enrolled, device, monkeypatch):
    """Screens only: the browser's passkey prompt can't be answered headless, so the page sits at its prompt with Try again."""
    from tests.test_local_auth import SoftKey
    from app import local_auth as la
    key = SoftKey()
    host = la.public_host()
    monkeypatch.setattr(la, "passkeys_available", lambda request: True)       # the test server is on 127.0.0.1, where passkeys are off
    monkeypatch.setattr(la, "rp_id_for", lambda request: host)
    options_json, challenge = la.registration_options(la.get_user(enrolled["id"]), rp_id=host)
    assert la.verify_registration(enrolled["id"], key.create(options_json, origin=server, rp_id=host), challenge, "", rp_id=host, origin=server)
    page = new_page(device)
    page.watch.muted = True
    page.goto(f"{server}/auth/login")
    page.shot("step-one")
    _step1(page, server, "owner", enrolled["password"])
    page.wait_for_url("**/auth/login/2")
    page.wait_for_selector("[data-second-passkey]")
    assert page.locator("[data-passkey=authenticate]").is_visible()
    page.click("[data-another-method] summary")
    page.wait_for_selector("[data-recovery-form] input[name=code]", state="visible")
    page.shot("step-two-passkey-another-method-open")
    page.context.clear_cookies()
    page.goto(f"{server}/auth/login")
    page.fill("[data-password-form] input[name=identifier]", "owner")
    page.click("[data-transition-link] button")
    page.wait_for_url("**/auth/login/passkey-first")
    page.wait_for_selector("[data-transition]")
    page.shot("transition-page")
