"""Local sign-in pages (task #706; #976 slice A; two steps since #991): /auth/login (step 1: the email or username and the password),
/auth/login/2 (step 2: the passkey prompt, or the 6-digit authenticator code, with "Use another method" for the other of those and the
recovery code), /auth/enrol (the restricted session: choose a password, add a second factor, download the recovery codes) and
/account/security. The rules are app/local_auth.py (credentials, and the transitional passkey-only path) and app/web_auth.py (sessions,
the gate). Every route 404s unless the instance is in local mode.

Every POST here is covered by app/origin_guard.py (they are page routes, not /api): a cross-site browser request is refused before it
reaches a handler. Answers at step 1 never say whether an email or username exists: an unknown, a disabled and a known one all get the
same page and the same words (a wrong password, no password at all, a passkey-only person: all one answer)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app import access, config, local_auth as la, task_summary, web_auth
from app.templating import templates

log = logging.getLogger("crewboss.web_auth")

_NO_STORE = {"Cache-Control": "no-store"}
FLOW_COOKIE = "__Host-crewboss_login"        # the identified-person step / a WebAuthn challenge
NOTICES = {"confirmed": "Confirmed.", "passkey-removed": "Passkey removed.", "passkey-added": "Passkey added.",
           "password-saved": "Password saved.", "authenticator-removed": "Authenticator app removed.",
           "transition-done": "Password saved. From now on you sign in with it, then your passkey. Make recovery codes below, in case you lose your device.",
           "email-saved": "Sign-in email saved.", "email-cleared": "Sign-in email removed.",
           "session-ended": "That session is signed out.", "prefs-saved": "Preference saved."}      # fixed texts: ?notice= is a key, never shown raw
GENERIC_FAIL = "Those sign-in details didn't work."
CODE_FAIL = "That code didn't work."
LAST_FACTOR = "That is your only second factor. Add a passkey or an authenticator app first; every account keeps at least one."


def _local_only() -> None:
    if web_auth.mode() != "local":
        raise HTTPException(404)


router = APIRouter(include_in_schema=False, dependencies=[Depends(_local_only)])


# --- helpers --------------------------------------------------------------------------------------------------------

def _flow_cookie() -> str:
    return web_auth.cookie_name(FLOW_COOKIE)


def _page(request: Request, template: str, status: int = 200, **ctx) -> Response:
    ctx.setdefault("passkeys_enabled", la.passkeys_available(request))
    return templates.TemplateResponse(request, template, ctx, status_code=status, headers=_NO_STORE)


def _account_page(request: Request, status: int = 200, **ctx) -> Response:
    """Account security in the NORMAL chrome (header, menu, phone bar): it is a signed-in page, not a sign-in step (owner 11-16)."""
    from app.routers.pages import render
    ctx.setdefault("passkeys_enabled", la.passkeys_available(request))
    resp = render(request, "pages/account_security.html", "home", **ctx)
    resp.status_code = status
    resp.headers.update(_NO_STORE)
    return resp


def _session(request: Request) -> dict | None:
    return web_auth.resolve_session(request.cookies.get(web_auth.session_cookie_name()))


def _issue(resp: Response, request: Request, token: str, max_age: int | None = None) -> None:
    web_auth.set_cookie(resp, web_auth.session_cookie_name(), token, max_age or web_auth.session_minutes() * 60)


def _meta(request: Request) -> dict:
    return {"ip": la.client_ip(request), "user_agent": request.headers.get("user-agent", "")}


def _locked_page(request: Request, template: str, secs: int, **ctx) -> Response:
    mins = max(1, (secs + 59) // 60)
    resp = _page(request, template, 429, error=f"Too many attempts. Try again in about {mins} minute{'s' if mins != 1 else ''}.", **ctx)
    resp.headers["Retry-After"] = str(secs)
    return resp


def _locked_json(secs: int) -> Response:
    return JSONResponse({"error": "Too many attempts. Try again later."}, status_code=429, headers={"Retry-After": str(secs), **_NO_STORE})


def _limits(request: Request, name: str | None = None) -> list[tuple[str, int]]:
    """The keys a sign-in attempt is counted and limited by: the address, the RESOLVED username from that address, and the username
    alone (a hard ceiling). `name` is the user's username when the identifier matched someone (so an email and a username for one person
    share one counter), else the text typed (so an unknown name is counted the same way)."""
    ip = la.client_ip(request)
    keys = [(la.ip_key(ip), la.IP_THRESHOLD)]
    if name:
        keys.append((la.user_ip_key(name, ip), la.USER_THRESHOLD))
        keys.append((la.user_key(name), la.USER_CEILING))
    return keys


def _full_session(request: Request) -> dict:
    s = _session(request)
    if not s or s["enrolment_only"] or not s["user_id"]:
        raise HTTPException(401, "Sign in first")
    return s


def _usable(user: dict | None) -> dict | None:
    return user if user and not user["disabled_at"] else None


def _identified(flow: dict) -> tuple[dict | None, str]:
    """(the identified user or None, the name to count attempts under). A disabled user is returned as None for every purpose but the
    counter name, which is their username (so the counter is the same as before they were disabled)."""
    user = la.get_user(flow["user_id"]) if flow["user_id"] else None
    return _usable(user), (user["username"] if user else flow["identifier"])


# --- sign-in: step 1 (the name and the password), step 2 (the second factor) ------------------------------------------------

def login_form(request: Request, next_path: str) -> Response:
    """GET /auth/login in local mode (auth_pages.login hands over here): step 1, the email or username and the password."""
    s = _session(request)
    if s and not s["enrolment_only"]:
        return RedirectResponse(web_auth.safe_next(next_path), status_code=303, headers=_NO_STORE)
    return _page(request, "pages/auth_login.html", step="password", next=web_auth.safe_next(next_path), error="", identifier="",
                 no_owner=not la.owner_exists())


def _step1_page(request: Request, status: int, nxt: str, ident: str, error: str) -> Response:
    return _page(request, "pages/auth_login.html", status, step="password", next=nxt, identifier=ident, error=error, no_owner=False)


def _open_enrolment(request: Request, user: dict, method: str, kind: str, stage: str | None = None, to: str = "/auth/enrol",
                    as_json: bool = False) -> Response:
    """A restricted session: it reaches nothing but the enrolment page until the stages for its kind are done."""
    web_auth.end_session(request.cookies.get(web_auth.session_cookie_name()))
    token = web_auth.create_local_session(user, method, enrolment_only=True, enrol_kind=kind, enrol_stage=stage, **_meta(request))
    log.info("sign-in: %s opened a restricted enrolment session (%s)", user["username"], method)
    resp = JSONResponse({"redirect": to}, headers=_NO_STORE) if as_json else RedirectResponse(to, status_code=303, headers=_NO_STORE)
    _issue(resp, request, token, config.ENROLMENT_SESSION_MINUTES * 60)
    web_auth.clear_cookie(resp, _flow_cookie())
    return resp


@router.post("/auth/login/password")
def password_step(request: Request, identifier: str = Form(""), password: str = Form(""), next: str = Form("/")):  # noqa: A002
    """Step 1, the only way in: the email or username AND the password. Every way of failing (no such person, a disabled one, a wrong
    password, a person with no password or no second factor yet) ends the same way: the same page, the same words, about the same time
    (a dummy hash is checked when there is nobody to check). A right password for a person with a second factor starts the 5 minute
    "password ok" state (an auth_flows row of kind 'login2', held by a cookie) and goes to step 2. A one-time TEMPORARY password an
    admin gave opens the restricted enrolment session instead."""
    nxt = web_auth.safe_next(next)
    ident = la.normalise_username(identifier)[:320]
    if not ident:
        return _step1_page(request, 400, nxt, "", "Enter your email or username and your password.")
    user = _usable(la.get_user_by_identifier(ident))
    name = user["username"] if user else ident
    limits = _limits(request, name)
    if wait := la.lockout_seconds(limits):
        return _locked_page(request, "pages/auth_login.html", wait, step="password", next=nxt, identifier=ident, no_owner=False)
    ip = la.client_ip(request)
    stored = user["password_hash"] if user else None
    temp = bool(user and user["password_temp"])
    typed = password[:1024]
    pw_ok, new_hash = la.verify_password(stored, la._normal_code(typed) if temp else typed)    # a dummy hash when there is no hash
    outcome = None
    if pw_ok and user:
        if temp:
            if la.consume_temp_password(user["id"], stored):
                outcome = _open_enrolment(request, user, "temp", "password")
        elif la.has_second_factor(user):
            if new_hash:
                la.replace_hash_if_current(user["id"], stored, new_hash)
            old = request.cookies.get(_flow_cookie())
            if old:
                la.drop_flow(old)
            token = la.start_flow("login2", user_id=user["id"], next_path=nxt, identifier=ident)
            outcome = RedirectResponse("/auth/login/2", status_code=303, headers=_NO_STORE)
            web_auth.set_cookie(outcome, _flow_cookie(), token, la.FLOW_MINUTES * 60)
    if outcome is None:
        la.record_failure(*[k for k, _ in limits])
        la.note_signin_ip(ip, False)
        return _step1_page(request, 401, nxt, ident, GENERIC_FAIL)
    la.note_signin_ip(ip, True)     # the password was right; step 2 reports the sign-in itself
    return outcome


def _flow2(request: Request) -> tuple[str | None, dict | None, dict | None]:
    """(the cookie token, the 'password ok' flow, its person). The person is None when the flow is missing or they were disabled since."""
    ftoken = request.cookies.get(_flow_cookie())
    flow = la.peek_flow(ftoken, "login2")
    user = _usable(la.get_user(flow["user_id"])) if flow and flow["user_id"] else None
    return ftoken, flow, (user if flow else None)


def _step2_ctx(request: Request, flow: dict, user: dict, **extra) -> dict:
    rp = la.rp_id_for(request)
    pk = bool(la.passkeys_available(request) and la.passkey_ids_for(user["id"], rp))
    totp = la.has_totp(user)
    extra.setdefault("show", "")
    return dict(step="second", next=flow["next_path"], identifier=flow["identifier"], no_owner=False, has_passkey=pk, has_totp=totp,
                passkeys_enabled=pk, **extra)


@router.get("/auth/login/2")
def second_step_form(request: Request):
    ftoken, flow, user = _flow2(request)
    if not flow or not user:
        return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
    return _page(request, "pages/auth_login.html", error="", **_step2_ctx(request, flow, user))


def _lost(request: Request) -> Response:
    return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)


def _finish_signin(request: Request, user: dict, flow: dict, ftoken: str | None, method: str, how: str, *, as_json: bool = False) -> Response:
    """Step 2 succeeded: the normal session, exactly as always (the old session is ended and a new token made, the cookies are set, the
    address is told, the line is logged)."""
    la.drop_flow(ftoken)
    la.totp_reset(user["id"])
    la.clear_failures(la.user_ip_key(user["username"], la.client_ip(request)))
    la.note_signin_ip(la.client_ip(request), True)
    web_auth.end_session(request.cookies.get(web_auth.session_cookie_name()))
    token = web_auth.create_local_session(user, method, **_meta(request))
    log.info("sign-in: %s (%s)", user["username"], how)
    target = web_auth.safe_next(flow["next_path"])
    resp = JSONResponse({"redirect": target}, headers=_NO_STORE) if as_json else RedirectResponse(target, status_code=303, headers=_NO_STORE)
    _issue(resp, request, token)
    web_auth.clear_cookie(resp, _flow_cookie())
    return resp


def _reserve_step2(request: Request, ftoken: str | None, user: dict, limits: list, *, streak: bool) -> tuple[str, int] | None:
    """Count a step-2 answer BEFORE it is judged, so concurrent guesses can't all be judged against a cap they would only reach afterwards:
    the flow's attempt count (one atomic UPDATE with the cap in it) and the person's lock streak (under a row lock; code and passkey
    guesses only). The address counters are raised only by a wrong answer (_second_failed). None = go ahead and judge it; else ("limit" | "lost" | "lock", seconds) = refuse without judging."""
    if wait := la.lockout_seconds(limits):
        return "limit", wait
    if la.reserve_flow_attempt(ftoken, "login2") is None:
        return "lost", 0
    if streak:
        state, secs = la.reserve_totp_attempt(user["id"])
        if state != "ok":
            return "lock", secs
    return None


def _second_failed(request: Request, ftoken: str | None, limits: list) -> None:
    """The answer was judged wrong: count it against the address and person counters (a right answer never does, so ordinary sign-ins
    can't add up to a lock), tell the front door, and end a flow that used its attempts. The flow attempt and the lock streak were
    already counted before it was judged."""
    la.record_failure(*[k for k, _ in limits])
    la.flow_cleanup(ftoken)
    la.note_signin_ip(la.client_ip(request), False)


@router.post("/auth/login/2/code")
def second_step_code(request: Request, code: str = Form("")):
    """Step 2 with the 6-digit authenticator code. A wrong or reused code counts toward the lock streak; the code is spent only here."""
    ftoken, flow, user = _flow2(request)
    if not flow or not user:
        return _lost(request)
    limits = _limits(request, user["username"])
    refusal = _reserve_step2(request, ftoken, user, limits, streak=True)
    if refusal:
        kind, secs = refusal
        if kind == "limit":
            return _locked_page(request, "pages/auth_login.html", secs, **_step2_ctx(request, flow, user, show="totp"))
        if kind == "lost":
            return _lost(request)
        la.note_signin_ip(la.client_ip(request), False)
        return _page(request, "pages/auth_login.html", 401, error=la.totp_lock_message(user) or CODE_FAIL,
                     **_step2_ctx(request, flow, user, show="totp"))
    step = la.match_totp_step(user, code[:64])        # spends nothing yet
    if la.has_totp(user) and step is not None and la.consume_totp_step(user["id"], step):
        return _finish_signin(request, user, flow, ftoken, "mfa", "password + authenticator")
    _second_failed(request, ftoken, limits)
    return _page(request, "pages/auth_login.html", 401, error=CODE_FAIL, **_step2_ctx(request, flow, user, show="totp"))


@router.post("/auth/login/2/recovery")
def second_step_recovery(request: Request, code: str = Form("")):
    """"Use another method" > a recovery code. It is spent now and opens a restricted session that sets up a NEW second factor, then
    new codes. It works through the code lock (that is what it is for); wrong ones are still rate-limited."""
    ftoken, flow, user = _flow2(request)
    if not flow or not user:
        return _lost(request)
    limits = _limits(request, user["username"])
    refusal = _reserve_step2(request, ftoken, user, limits, streak=False)
    if refusal:
        if refusal[0] == "limit":
            return _locked_page(request, "pages/auth_login.html", refusal[1], **_step2_ctx(request, flow, user, show="recovery"))
        return _lost(request)
    if not la.use_recovery_code(user["id"], code[:64]):
        _second_failed(request, ftoken, limits)
        return _page(request, "pages/auth_login.html", 401, error=CODE_FAIL, **_step2_ctx(request, flow, user, show="recovery"))
    la.drop_flow(ftoken)
    la.totp_reset(user["id"])         # a recovery code is a second factor: it clears the guess count
    la.clear_failures(la.user_ip_key(user["username"], la.client_ip(request)))
    return _open_enrolment(request, user, "recovery", "recovery", stage="totp")


def _need_passkeys(request: Request) -> None:
    if not la.passkeys_available(request):
        raise HTTPException(403, "Passkeys aren't available at this address")


@router.post("/auth/login/2/passkey/options")
def second_step_passkey_options(request: Request):
    """Options for the browser's passkey prompt: allowCredentials is THIS person's passkeys that work at this address, never empty."""
    _need_passkeys(request)
    ftoken, flow, user = _flow2(request)
    if not flow or not user:
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    wait = la.lockout_seconds(_limits(request, user["username"]))
    if wait:
        return _locked_json(wait)
    if la.totp_lock(user)[0] != "ok":
        return JSONResponse({"error": la.totp_lock_message(user)}, status_code=429, headers=_NO_STORE)
    rp = la.rp_id_for(request)
    if not la.passkey_ids_for(user["id"], rp):
        return JSONResponse({"error": "You have no passkey that works at this address."}, status_code=404, headers=_NO_STORE)
    options_json, challenge = la.authentication_options(user["id"], rp_id=rp)
    if not la.set_flow_challenge(ftoken, "login2", challenge):
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    return Response(options_json, media_type="application/json", headers=_NO_STORE)


@router.post("/auth/login/2/passkey/verify")
def second_step_passkey_verify(request: Request, credential: dict = Body(...)):
    """A passkey assertion is step 2 only if it verifies, with user verification, for THE person who gave the password."""
    _need_passkeys(request)
    ftoken, flow, user = _flow2(request)
    if not flow or not user:
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    limits = _limits(request, user["username"])
    refusal = _reserve_step2(request, ftoken, user, limits, streak=True)
    if refusal:
        kind, secs = refusal
        if kind == "limit":
            return _locked_json(secs)
        if kind == "lost":
            return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
        return JSONResponse({"error": la.totp_lock_message(user)}, status_code=429, headers=_NO_STORE)
    challenge = la.take_flow_challenge(ftoken, "login2")
    rp = la.rp_id_for(request)
    ok = bool(challenge and la.verify_authentication(credential, challenge, only_user_id=user["id"], rp_id=rp,
                                                     origin=la.origin_for(request, rp)) == user["id"])
    if not ok:
        _second_failed(request, ftoken, limits)
        return JSONResponse({"error": "That passkey didn't work."}, status_code=401, headers=_NO_STORE)
    return _finish_signin(request, user, flow, ftoken, "passkey", "password + passkey", as_json=True)


# --- TRANSITIONAL (#991): a person with a passkey and NO password chooses one ---------------------------------------------------

@router.post("/auth/login/passkey-first")
def transition_start(request: Request, identifier: str = Form(""), next: str = Form("/")):  # noqa: A002
    """"First time since the sign-in change? Use your passkey." The typed name starts a 'login_id' flow whether or not it is anyone, so
    the answer says nothing about accounts. Every submission is counted against the address."""
    _need_passkeys(request)
    nxt = web_auth.safe_next(next)
    ident = la.normalise_username(identifier)[:320]
    if not ident:
        return _step1_page(request, 400, nxt, "", "Type your email or username first, then choose this.")
    user = la.get_user_by_identifier(ident)
    ip_step = la.idstep_key(la.client_ip(request))
    wait = la.lockout_seconds(_limits(request, None) + [(ip_step, la.ID_STEP_THRESHOLD)])
    if wait:
        return _locked_page(request, "pages/auth_login.html", wait, step="password", next=nxt, identifier=ident, no_owner=False)
    la.record_failure(ip_step)
    old = request.cookies.get(_flow_cookie())
    if old:
        la.drop_flow(old)
    token = la.start_flow("login_id", user_id=user["id"] if user else None, next_path=nxt, identifier=ident)
    resp = RedirectResponse("/auth/login/passkey-first", status_code=303, headers=_NO_STORE)
    web_auth.set_cookie(resp, _flow_cookie(), token, la.FLOW_MINUTES * 60)
    return resp


def _transition_flow(request: Request) -> tuple[str | None, dict | None, dict | None, str]:
    """(token, flow, the person ONLY if the path can help them, the name to count under). Eligible = usable, NO password at all, and a
    passkey that works at this address. An account that has a password is never eligible."""
    ftoken = request.cookies.get(_flow_cookie())
    flow = la.peek_flow(ftoken, "login_id")
    if not flow:
        return ftoken, None, None, ""
    user = la.get_user(flow["user_id"]) if flow["user_id"] else None
    name = user["username"] if user else flow["identifier"]
    usable = _usable(user)
    eligible = usable if (usable and not usable["password_hash"] and la.passkey_ids_for(usable["id"], la.rp_id_for(request))) else None
    return ftoken, flow, eligible, name


@router.get("/auth/login/passkey-first")
def transition_form(request: Request):
    _need_passkeys(request)
    flow = la.peek_flow(request.cookies.get(_flow_cookie()), "login_id")
    if not flow:
        return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
    return _page(request, "pages/auth_login.html", error="", step="transition", next=flow["next_path"], identifier=flow["identifier"],
                 no_owner=False)


@router.post("/auth/login/passkey-first/options")
def transition_options(request: Request):
    _need_passkeys(request)
    ftoken, flow, user, name = _transition_flow(request)
    if not flow:
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    if wait := la.lockout_seconds(_limits(request, name)):
        return _locked_json(wait)
    rp = la.rp_id_for(request)
    # EMPTY allowCredentials for everyone (discoverable credentials: the browser lists what it holds), so the options say nothing about
    # who has an account; verify accepts only a credential that belongs to the typed account and only while that account is eligible.
    options_json, challenge = la.authentication_options(rp_id=rp)
    if not la.set_flow_challenge(ftoken, "login_id", challenge):
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    return Response(options_json, media_type="application/json", headers=_NO_STORE)


@router.post("/auth/login/passkey-first/verify")
def transition_verify(request: Request, credential: dict = Body(...)):
    """If the passkey is right for this person AND they have no password, a restricted session opens whose only stage is "choose a
    password". Anything else is the same generic failure."""
    _need_passkeys(request)
    ftoken, flow, user, name = _transition_flow(request)
    if not flow:
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    limits = _limits(request, name)
    if wait := la.lockout_seconds(limits):
        return _locked_json(wait)
    if la.reserve_flow_attempt(ftoken, "login_id") is None:          # counted BEFORE it is judged (atomic, with the cap)
        return JSONResponse({"error": "Start again from the sign-in page."}, status_code=401, headers=_NO_STORE)
    challenge = la.take_flow_challenge(ftoken, "login_id")
    rp = la.rp_id_for(request)
    ok = bool(challenge and user and la.verify_authentication(credential, challenge, only_user_id=user["id"], rp_id=rp,
                                                              origin=la.origin_for(request, rp)) == user["id"])
    if ok:       # re-read: the answer must hold for an account that STILL has no password
        fresh = la.get_user(user["id"])
        ok = bool(fresh and not fresh["disabled_at"] and not fresh["password_hash"])
    if not ok:
        la.note_signin_ip(la.client_ip(request), False)
        la.record_failure(*[k for k, _ in limits])
        la.flow_cleanup(ftoken)
        return JSONResponse({"error": "That passkey didn't work."}, status_code=401, headers=_NO_STORE)
    la.drop_flow(ftoken)
    la.clear_failures(la.user_ip_key(name, la.client_ip(request)))
    la.note_signin_ip(la.client_ip(request), True)
    return _open_enrolment(request, user, "passkey", "passkey", as_json=True)


# --- enrolment: the restricted session chooses a password, adds a second factor, saves the recovery codes ----------------------

def _enrol_session(request: Request) -> dict:
    s = _session(request)
    if not s or not s["user_id"]:
        raise HTTPException(401, "Sign in first")
    return s


def _stage(s: dict) -> str:
    """The restricted session's stage: 'password' -> 'totp' (the second factor: a passkey or an authenticator app) -> 'codes'. A session
    begun under #809 ('passkey') starts at 'password'."""
    return "password" if s["enrol_stage"] == "passkey" else s["enrol_stage"]


def _old_recovery(s: dict) -> bool:
    """A recovery session opened before #991 (it still has to type the current password). They are ended: sign in again."""
    return s["enrolment_only"] and s["enrol_kind"] == "recovery" and _stage(s) == "password"


def _restricted(request: Request, want: str) -> dict | Response:
    """The restricted session, when it is at stage `want`; otherwise a redirect back to /auth/enrol (which shows the stage it is
    really at). A stage can only be moved forward by the handler that earns it, so none can be skipped."""
    s = _enrol_session(request)
    if not s["enrolment_only"]:
        return RedirectResponse("/account/security", status_code=303, headers=_NO_STORE)
    if _old_recovery(s):
        web_auth.end_session(request.cookies.get(web_auth.session_cookie_name()))
        return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
    if _stage(s) != want:
        return RedirectResponse("/auth/enrol", status_code=303, headers=_NO_STORE)
    return s


def _enrol_ctx(s: dict, **extra) -> dict:
    user = la.get_user(s["user_id"])
    return dict(user=user, stage=_stage(s), kind=s["enrol_kind"], codes=extra.pop("codes", None), error=extra.pop("error", ""),
                totp=extra.pop("totp", None), app_mode=extra.pop("app_mode", False), **extra)


def _totp_ctx(user: dict) -> dict:
    """The QR code and typed-in key for the pending authenticator secret (a reload shows the same one, so a scanned code stays valid)."""
    secret = la.pending_totp(user["id"])
    if not secret:
        secret, _uri, qr = la.begin_totp(user)
    else:
        secret, _uri, qr = la.totp_view(secret, user)
    return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "qr": qr}


def _wants_app(request: Request) -> bool:
    """The second-factor stage shows the passkey first where passkeys are available; ?m=app (or no passkeys here) shows the app."""
    return request.query_params.get("m") == "app" or not la.passkeys_available(request)


@router.get("/auth/enrol", name="enrol")
def enrol_page(request: Request):
    s = _session(request)
    if not s or not s["user_id"]:
        return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
    if not s["enrolment_only"]:
        return RedirectResponse("/account/security", status_code=303, headers=_NO_STORE)
    if _old_recovery(s):
        web_auth.end_session(request.cookies.get(web_auth.session_cookie_name()))
        return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
    ctx = _enrol_ctx(s, app_mode=_wants_app(request))
    if ctx["stage"] == "totp" and ctx["app_mode"]:
        if problem := la.key_problem():
            return _page(request, "pages/auth_enrol.html", 503, **{**ctx, "error": problem})
        ctx["totp"] = _totp_ctx(ctx["user"])
    return _page(request, "pages/auth_enrol.html", **ctx)


@router.post("/auth/enrol/password")
def enrol_password(request: Request, password: str = Form(""), confirm: str = Form("")):
    """Stage 1, after a temporary password (or the transitional passkey check): choose a password. A temporary-password person then adds
    a second factor; a passkey person already has one and is done (a normal session)."""
    s = _restricted(request, "password")
    if isinstance(s, Response):
        return s
    user = la.get_user(s["user_id"])
    if problem := la.key_problem():
        return _page(request, "pages/auth_enrol.html", 503, **_enrol_ctx(s, error=problem))
    if password != confirm:
        return _page(request, "pages/auth_enrol.html", 400, **_enrol_ctx(s, error="The two passwords don't match."))
    if problem := la.password_problem(password, user["username"] or ""):
        return _page(request, "pages/auth_enrol.html", 400, **_enrol_ctx(s, error=problem))
    if s["enrol_kind"] == "passkey":
        # TRANSITIONAL: only for an account that still has no password and does have a passkey (the second factor is already there).
        if user["password_hash"] or not la.passkey_count(user["id"]):
            web_auth.end_session(request.cookies.get(web_auth.session_cookie_name()))
            return RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
        la.set_chosen_password(user["id"], password)
        if not la.recovery_codes_left(user["id"]):      # no recovery codes yet: they are made and downloaded before the normal session
            web_auth.set_enrol_stage(s["id"], "codes")
            return RedirectResponse("/auth/enrol", status_code=303, headers=_NO_STORE)
        web_auth.end_user_sessions(user["id"])
        token = web_auth.create_local_session(user, "passkey", **_meta(request))
        log.info("sign-in: %s chose a password (passkey transition)", user["username"])
        resp = RedirectResponse("/account/security?notice=transition-done", status_code=303, headers=_NO_STORE)
        _issue(resp, request, token)
        return resp
    la.set_chosen_password(user["id"], password)
    web_auth.set_enrol_stage(s["id"], "totp")
    return RedirectResponse("/auth/enrol", status_code=303, headers=_NO_STORE)


@router.post("/auth/enrol/totp")
def enrol_totp(request: Request, code: str = Form("")):
    """Stage 2 with an authenticator app: a correct 6-digit code makes it live (and replaces any old one). Then the recovery codes."""
    s = _restricted(request, "totp")
    if isinstance(s, Response):
        return s
    user = la.get_user(s["user_id"])
    limits = _limits(request, user["username"])
    if wait := la.lockout_seconds(limits):
        return _locked_page(request, "pages/auth_enrol.html", wait, **_enrol_ctx(s, totp=_totp_ctx(user), app_mode=True))
    if not la.confirm_totp(user["id"], code[:32]):
        la.record_failure(*[k for k, _ in limits])
        return _page(request, "pages/auth_enrol.html", 400, **_enrol_ctx(s, error=CODE_FAIL, totp=_totp_ctx(user), app_mode=True))
    if s["enrol_kind"] == "recovery":
        la.retire_other_factors(user["id"], "totp")      # a lost phone may hold passkeys too: only the app just confirmed stays
    la.end_other_sessions(user["id"], s["id"])      # whoever held the old authenticator is out the moment the new one is live (this session stays)
    web_auth.set_enrol_stage(s["id"], "codes")
    return RedirectResponse("/auth/enrol", status_code=303, headers=_NO_STORE)


@router.post("/auth/enrol/factor/passkey/options")
def enrol_passkey_options(request: Request):
    """Stage 2 with a passkey (where passkeys are available): the options for adding one, from the restricted session."""
    _need_passkeys(request)
    s = _restricted(request, "totp")
    if isinstance(s, Response):
        return JSONResponse({"error": "Not at this step."}, status_code=409, headers=_NO_STORE)
    options_json, challenge = la.registration_options(la.get_user(s["user_id"]), rp_id=la.rp_id_for(request))
    token = la.start_flow("passkey_reg", user_id=s["user_id"], challenge=challenge, session_id=s["id"])
    resp = Response(options_json, media_type="application/json", headers=_NO_STORE)
    web_auth.set_cookie(resp, _flow_cookie(), token, la.FLOW_MINUTES * 60)
    return resp


@router.post("/auth/enrol/factor/passkey/verify")
def enrol_passkey_verify(request: Request, payload: dict = Body(...)):
    _need_passkeys(request)
    s = _restricted(request, "totp")
    if isinstance(s, Response):
        return JSONResponse({"error": "Not at this step."}, status_code=409, headers=_NO_STORE)
    flow = la.take_flow(request.cookies.get(_flow_cookie()), "passkey_reg")
    credential = payload.get("credential")
    rp = la.rp_id_for(request)
    if (not flow or flow["user_id"] != s["user_id"] or flow["session_id"] != s["id"] or not isinstance(credential, dict)
            or not la.verify_registration(s["user_id"], credential, bytes(flow["challenge"]), str(payload.get("name") or ""),
                                          rp_id=rp, origin=la.origin_for(request, rp))):
        return JSONResponse({"error": "That passkey couldn't be added. Try again."}, status_code=400, headers=_NO_STORE)
    if s["enrol_kind"] == "recovery":
        la.retire_other_factors(s["user_id"], "passkey")     # only the passkey just added stays: the old authenticator and older passkeys go
    la.end_other_sessions(s["user_id"], s["id"])
    web_auth.set_enrol_stage(s["id"], "codes")
    resp = JSONResponse({"ok": True, "redirect": "/auth/enrol"}, headers=_NO_STORE)
    web_auth.clear_cookie(resp, _flow_cookie())
    return resp


def _codes_session(request: Request) -> dict:
    """Stage 3 needs the stage, a password AND a second factor confirmed by the stages before it."""
    s = _enrol_session(request)
    if not s["enrolment_only"] or _stage(s) != "codes" or not la.can_sign_in(la.get_user(s["user_id"]), request):
        raise HTTPException(409, "Finish the earlier steps first")
    return s


@router.post("/auth/enrol/codes")
def enrol_codes(request: Request):
    """Make the recovery codes (they replace any earlier set, which is void from now) and show them ONCE."""
    s = _codes_session(request)
    if problem := la.key_problem():
        return _page(request, "pages/auth_enrol.html", 503, **_enrol_ctx(s, error=problem))
    return _page(request, "pages/auth_enrol.html", **_enrol_ctx(s, codes=la.new_recovery_codes(s["user_id"])))


@router.post("/auth/enrol/complete")
def enrol_complete(request: Request, saved: str = Form("")):
    """"I've saved them": the restricted session ends and a normal one starts (the password stays). The codes must have been made in this
    session AND the person must have said they saved them."""
    s = _codes_session(request)
    if saved not in ("on", "1", "true") or not la.fresh_recovery_codes_since(s["user_id"], s["id"]):
        return _page(request, "pages/auth_enrol.html", 400, **_enrol_ctx(s, error="Make your recovery codes and tick that you've saved them first."))
    user = la.get_user(s["user_id"])
    web_auth.end_user_sessions(user["id"])          # a finished enrolment (a recovery code, a new second factor) ends EVERY earlier sign-in
    method = "passkey" if la.passkey_count(user["id"]) and not la.has_totp(user) else "mfa"
    token = web_auth.create_local_session(user, method, **_meta(request))
    log.info("sign-in: %s finished enrolment (%s)", user["username"], s["enrol_kind"])
    resp = RedirectResponse("/", status_code=303, headers=_NO_STORE)
    _issue(resp, request, token)
    return resp


# --- the account page --------------------------------------------------------------------------------------------------

def _account_ctx(request: Request, s: dict, **extra) -> dict:
    user = la.get_user(s["user_id"])
    passkeys = la.list_passkeys(user["id"])
    return dict(user=user, passkeys=passkeys, has_totp=la.has_totp(user), has_password=la.has_password(user),
                last_factor=(la.usable_passkey_count(user["id"], request) + (1 if la.has_totp(user) else 0)) <= 1,
                recovery_left=la.recovery_codes_left(user["id"]), factor_fresh=s["factor_fresh"], error=extra.pop("error", ""),
                notice=extra.pop("notice", ""), codes=extra.pop("codes", None), totp=extra.pop("totp", None),
                sessions=web_auth.list_user_sessions(user["id"], s["id"]), **extra)


@router.get("/account/security")
def account_page(request: Request):
    s = _full_session(request)
    return _account_page(request, **_account_ctx(request, s, notice=NOTICES.get(request.query_params.get("notice", ""), "")))


prefs_router = APIRouter(include_in_schema=False)      # every sign-in mode (the rest of this module is local-only)


def _pref_user(request: Request) -> dict:
    """Whoever is signed in, local account or Microsoft (OIDC) sign-in: preferences are the person's own and need no fresh factor."""
    try:
        return web_auth.signed_in_user_row(request)
    except PermissionError:
        raise HTTPException(401, "Sign in first") from None


@prefs_router.get("/account/preferences")
def preferences_page(request: Request):
    from app.routers.pages import render
    user = _pref_user(request)
    resp = render(request, "pages/account_preferences.html", "home", runner_summaries=task_summary.runner_summaries_on(user["id"]),
                  notice=NOTICES.get(request.query_params.get("notice", ""), ""))
    resp.headers.update(_NO_STORE)
    return resp


@prefs_router.post("/account/preferences/runner-summaries")
def set_runner_summaries(request: Request, on: str = Form("")):
    """Your own preference "Use my runner for task summaries" (users.use_runner_summaries)."""
    task_summary.set_runner_summaries(_pref_user(request)["id"], on == "1")
    return RedirectResponse("/account/preferences?notice=prefs-saved", status_code=303, headers=_NO_STORE)


@router.get("/account/security/stepup-info")
def stepup_info(request: Request):
    """For the step-up dialog: may it offer 'Use my passkey instead'? (Passkeys available here AND this person has one.)"""
    s = _full_session(request)
    return JSONResponse({"passkey": bool(la.passkeys_available(request) and la.passkey_count(s["user_id"]))}, headers=_NO_STORE)


@router.post("/account/security/reauth")
def reauth(request: Request, code: str = Form("")):
    """Confirm it's you again with a fresh 6-digit authenticator code (never a recovery code: those aren't burned on step-ups).
    Sensitive actions then work for 5 minutes. The code shares its replay guard with sign-in, so a code used there can't be reused."""
    s = _full_session(request)
    user = la.get_user(s["user_id"])
    wants_json = "application/json" in (request.headers.get("accept") or "")
    limits = _limits(request, user["username"])
    wait = la.lockout_seconds(limits)
    if wait:
        return _locked_json(wait) if wants_json else _locked_page(request, "pages/account_security.html", wait, **_account_ctx(request, s))
    if msg := la.totp_lock_message(user):
        if wants_json:
            return JSONResponse({"error": msg}, status_code=429, headers=_NO_STORE)
        return _account_page(request, 429, **_account_ctx(request, s, error=msg))
    if not la.verify_totp(user, code[:32], count_failure=False):
        la.record_failure(*[k for k, _ in limits])
        if la.step_up_failed(s["id"], user["id"]):           # 10 wrong codes in this session: it is signed out (the sign-in lock is untouched)
            if wants_json:
                resp = JSONResponse({"error": "Too many wrong codes. You have been signed out."}, status_code=401, headers=_NO_STORE)
            else:
                resp = RedirectResponse("/auth/login", status_code=303, headers=_NO_STORE)
            web_auth.clear_cookie(resp, web_auth.session_cookie_name())
            return resp
        if wants_json:
            return JSONResponse({"error": "That code didn't work. If you just signed in, wait for the next 6-digit code."},
                                status_code=401, headers=_NO_STORE)
        return _account_page(request, 400, **_account_ctx(request, s, error=CODE_FAIL))
    web_auth.mark_factor_fresh(s["id"])
    if wants_json:
        return JSONResponse({"ok": True}, headers=_NO_STORE)
    return RedirectResponse("/account/security?notice=confirmed", status_code=303, headers=_NO_STORE)


@router.post("/account/security/passkey/options")
def reauth_passkey_options(request: Request):
    _need_passkeys(request)
    s = _full_session(request)
    options_json, challenge = la.authentication_options(s["user_id"], rp_id=la.rp_id_for(request))
    token = la.start_flow("passkey_auth", user_id=s["user_id"], challenge=challenge, session_id=s["id"])
    resp = Response(options_json, media_type="application/json", headers=_NO_STORE)
    web_auth.set_cookie(resp, _flow_cookie(), token, la.FLOW_MINUTES * 60)
    return resp


@router.post("/account/security/passkey/verify")
def reauth_passkey_verify(request: Request, credential: dict = Body(...)):
    _need_passkeys(request)
    s = _full_session(request)
    flow = la.take_flow(request.cookies.get(_flow_cookie()), "passkey_auth")
    rp = la.rp_id_for(request)
    if (not flow or flow["session_id"] != s["id"] or flow["user_id"] != s["user_id"]
            or la.verify_authentication(credential, bytes(flow["challenge"]), only_user_id=s["user_id"], rp_id=rp,
                                        origin=la.origin_for(request, rp)) != s["user_id"]):
        la.record_failure(la.ip_key(la.client_ip(request)))
        return JSONResponse({"error": "That passkey didn't work."}, status_code=401, headers=_NO_STORE)
    web_auth.mark_factor_fresh(s["id"])           # the 5-minute account actions AND the step-up window count from now
    return JSONResponse({"redirect": "/account/security?notice=confirmed"}, headers=_NO_STORE)


def _account_fresh(request: Request) -> tuple[dict, Response | None]:
    s = _full_session(request)
    if s["factor_fresh"]:
        return s, None
    return s, _account_page(request, 403, **_account_ctx(request, s, error="Confirm it's you first (the box at the top)."))


# --- adding passkeys (optional) and the password + authenticator backup, from a signed-in session ---------------------------

@router.post("/auth/enrol/passkey/options")
def passkey_reg_options(request: Request):
    _need_passkeys(request)
    s, refuse = _account_fresh(request)
    if refuse:
        return JSONResponse({"error": "Confirm it's you first."}, status_code=403, headers=_NO_STORE)
    options_json, challenge = la.registration_options(la.get_user(s["user_id"]), rp_id=la.rp_id_for(request))
    token = la.start_flow("passkey_reg", user_id=s["user_id"], challenge=challenge, session_id=s["id"])
    resp = Response(options_json, media_type="application/json", headers=_NO_STORE)
    web_auth.set_cookie(resp, _flow_cookie(), token, la.FLOW_MINUTES * 60)
    return resp


@router.post("/auth/enrol/passkey/verify")
def passkey_reg_verify(request: Request, payload: dict = Body(...)):
    _need_passkeys(request)
    s, refuse = _account_fresh(request)
    if refuse:
        return JSONResponse({"error": "Confirm it's you first."}, status_code=403, headers=_NO_STORE)
    flow = la.take_flow(request.cookies.get(_flow_cookie()), "passkey_reg")
    credential = payload.get("credential")
    rp = la.rp_id_for(request)
    if (not flow or flow["user_id"] != s["user_id"] or flow["session_id"] != s["id"] or not isinstance(credential, dict)
            or not la.verify_registration(s["user_id"], credential, bytes(flow["challenge"]), str(payload.get("name") or ""),
                                          rp_id=rp, origin=la.origin_for(request, rp))):
        return JSONResponse({"error": "That passkey couldn't be added. Try again."}, status_code=400, headers=_NO_STORE)
    resp = JSONResponse({"ok": True, "redirect": "/account/security?notice=passkey-added"}, headers=_NO_STORE)
    web_auth.clear_cookie(resp, _flow_cookie())
    return resp


@router.post("/account/security/password")
def set_password(request: Request, password: str = Form(""), confirm: str = Form("")):
    """Choose or change the password (needs the fresh confirmation)."""
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    user = la.get_user(s["user_id"])
    problem = ("The two passwords don't match." if password != confirm else la.password_problem(password, user["username"] or ""))
    if problem:
        return _account_page(request, 400, **_account_ctx(request, s, error=problem))
    la.set_chosen_password(user["id"], password)
    la.end_other_sessions(user["id"], s["id"])
    return RedirectResponse("/account/security?notice=password-saved", status_code=303, headers=_NO_STORE)


def _password_first(s: dict) -> str:
    """The authenticator app is step 2 on the account page: it is refused until a password has been chosen (a temporary one does not count)."""
    user = la.get_user(s["user_id"])
    return "" if (user["password_hash"] and not user["password_temp"]) else "Choose a password first (step 1), then set up the authenticator app."


@router.post("/account/security/authenticator/start")
def authenticator_start(request: Request):
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    if msg := _password_first(s):
        return _account_page(request, 400, **_account_ctx(request, s, error=msg))
    if problem := la.key_problem():
        return _account_page(request, 503, **_account_ctx(request, s, error=problem))
    user = la.get_user(s["user_id"])
    _secret, _uri, qr = la.begin_totp(user)
    return _account_page(request, **_account_ctx(request, s, totp=_totp_ctx(user)))


@router.post("/account/security/authenticator/confirm")
def authenticator_confirm(request: Request, code: str = Form("")):
    """A correct code from the new authenticator makes it live (replacing any old one) and gives a fresh set of recovery codes."""
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    if msg := _password_first(s):
        return _account_page(request, 400, **_account_ctx(request, s, error=msg))
    user = la.get_user(s["user_id"])
    limits = _limits(request, user["username"])
    if wait := la.lockout_seconds(limits):
        return _locked_page(request, "pages/account_security.html", wait, **_account_ctx(request, s))
    if not la.confirm_totp(user["id"], code[:32]):
        la.record_failure(*[k for k, _ in limits])
        return _account_page(request, 400, **_account_ctx(request, s, error=CODE_FAIL, totp=_totp_ctx(user)))
    la.end_other_sessions(user["id"], s["id"])
    return _account_page(request, **_account_ctx(request, s, codes=la.new_recovery_codes(user["id"]), notice="Authenticator app set up."))


@router.post("/account/security/passkeys/{cred_id}/remove")
def passkey_remove(request: Request, cred_id: int):
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    if not la.remove_passkey(s["user_id"], cred_id, request):
        return _account_page(request, 400,
                     **_account_ctx(request, s, error=LAST_FACTOR))
    return RedirectResponse("/account/security?notice=passkey-removed", status_code=303, headers=_NO_STORE)


@router.post("/account/security/authenticator/remove")
def authenticator_remove(request: Request):
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    if not la.remove_totp(s["user_id"], request):
        return _account_page(request, 400, **_account_ctx(request, s, error=LAST_FACTOR))
    la.end_other_sessions(s["user_id"], s["id"])
    return RedirectResponse("/account/security?notice=authenticator-removed", status_code=303, headers=_NO_STORE)


@router.post("/account/security/recovery/regenerate")
def recovery_regenerate(request: Request):
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    codes = la.new_recovery_codes(s["user_id"])
    la.end_other_sessions(s["user_id"], s["id"])    # the old codes are void, and so is every other sign-in made with them
    return _account_page(request, **_account_ctx(request, s, codes=codes))


@router.post("/account/security/email")
def set_email(request: Request, email: str = Form("")):
    """The sign-in email: an identifier only, never mailed. Changing it needs the same fresh second factor as other sign-in settings."""
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    try:
        la.set_email(s["user_id"], email)
    except ValueError as exc:
        return _account_page(request, 400, **_account_ctx(request, s, error=str(exc)))
    except la.EmailTaken:
        return _account_page(request, 400, **_account_ctx(request, s, error="That email is already used for another sign-in."))
    return RedirectResponse("/account/security?notice=" + ("email-saved" if email.strip() else "email-cleared"), status_code=303,
                            headers=_NO_STORE)


@router.post("/account/security/sessions/{session_id}/end")
def session_end(request: Request, session_id: int):
    """Sign ONE of this user's sessions out (another browser, or this one). Not a sensitive change, so no fresh factor needed."""
    s = _full_session(request)
    web_auth.end_user_session(s["user_id"], session_id)
    if session_id == s["id"]:
        resp = RedirectResponse("/auth/signed-out", status_code=303, headers=_NO_STORE)
        web_auth.clear_cookie(resp, web_auth.session_cookie_name())
        return resp
    return RedirectResponse("/account/security?notice=session-ended", status_code=303, headers=_NO_STORE)


@router.post("/account/security/signout-everywhere")
def signout_everywhere(request: Request):
    s, refuse = _account_fresh(request)
    if refuse:
        return refuse
    from app.db import get_cursor
    with get_cursor() as cur:
        cur.execute("UPDATE users SET session_epoch = session_epoch + 1 WHERE id = %s", (s["user_id"],))
    web_auth.end_user_sessions(s["user_id"])
    resp = RedirectResponse("/auth/signed-out", status_code=303, headers=_NO_STORE)
    web_auth.clear_cookie(resp, web_auth.session_cookie_name())
    return resp
