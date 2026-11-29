#!/usr/bin/env python3
"""Retake the README screenshots (docs/images/*.png) from a throwaway demo install with wholly fictional data.

    python scripts/readme_screenshots.py [OUT_DIR]          # default OUT_DIR = docs/images

Needs: Docker (a throwaway postgres:16-alpine on a free loopback port, removed at the end), Playwright for Python with a Chromium
headless shell (python -m playwright install chromium-headless-shell), the app's requirements, and the three gitignored build outputs
(app/static/css/app.css, js/htmx.min.js, js/alpine.min.js: see tests/e2e/README.md). Never touches a live install: its own database,
its own instance folder, no network.

Everything seeded here is made up: "Northwind Robotics", "Sam Lee", example.com addresses, a fictional repo.
"""
import glob
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "images"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PG_NAME, PG_PORT, APP_PORT = f"crewboss-shots-{os.getpid()}", free_port(), free_port()
HOME = tempfile.mkdtemp(prefix="crewboss-shots-home-")
with open(os.path.join(HOME, "instance.yaml"), "w") as fh:
    fh.write("name: Crewboss\ntimezone: Australia/Sydney\npublic_url: http://127.0.0.1:%d\norigin_hosts:\n  - 127.0.0.1:%d\n" % (APP_PORT, APP_PORT))
os.environ.update({
    "DATABASE_URL": f"postgresql://postgres:test@127.0.0.1:{PG_PORT}/shots", "CREWBOSS_HOME": HOME,
    "CREWBOSS_WEB_AUTH": "off", "CREWBOSS_OVERSEER_PROJECT": "", "CREWBOSS_ERP_HEALTH_POLL_SECONDS": "0", "CREWBOSS_ERP_HEALTH_URL": "",
    "CREWBOSS_DRIFT_POLL_SECONDS": "0", "CREWBOSS_DEPLOY_POLL_SECONDS": "0", "CREWBOSS_SERVER_PROBE_SECONDS": "0", "CREWBOSS_TLS_CHECK": "off",
    "CREWBOSS_TLS_CHECK_INTERVAL_SECONDS": "0", "CREWBOSS_PUSH_SWEEP_SECONDS": "0", "CREWBOSS_PLANNING_REMINDER_SECONDS": "0",
    "CREWBOSS_PLATFORM_KEYS_POLL_SECONDS": "0", "CREWBOSS_PLATFORM_KEYS_FILE": "/nonexistent", "CREWBOSS_PLATFORM_KEYS_URL": "",
    "CREWBOSS_VAPID_KEY_FILE": "/nonexistent/vapid.pem", "CREWBOSS_CA_UPLOADS_DIR": tempfile.mkdtemp(prefix="crewboss-shots-up-"),
})


def docker(*a, check=True):
    return subprocess.run(["docker", *a], check=check, capture_output=True, text=True)


TASKS = [  # (title, body, priority, stream, status, assignee)
    ("Checkout: add Apple Pay and Google Pay buttons", "Wallet payments are the headline of this release.", "must", "feature", "doing", "ai"),
    ("Product search returns stale results after a price change", "Search shows the old price for up to an hour after a product is edited.", "must", "bug", "review", "ai"),
    ("Order confirmation email shows the wrong shipping date", "The date uses the warehouse time zone, not the customer's.", "should", "bug", "ready", "ai"),
    ("Wishlist: share a list by link", "Customers keep asking for this.", "should", "feature", "ready", "ai"),
    ("Cart drawer flickers on slow connections", "", "could", "bug", "backlog", "ai"),
    ("Discount codes: stackable rules", "Let a customer use a percentage code and a fixed-amount code on one order.", "should", "feature", "backlog", "owner"),
    ("Add product reviews with photos", "", "could", "feature", "backlog", "ai"),
    ("Fix 404 on the legacy /shop URLs", "", "must", "bug", "done", "ai"),
    ("Upgrade the image pipeline to AVIF", "", "could", "tweak", "done", "ai"),
    ("Dark mode for the account pages", "", "could", "feature", "done", "ai"),
]


def seed():
    """All fictional: Northwind Robotics, Sam Lee, example.com."""
    from psycopg.types.json import Jsonb
    from app import access, external_models, local_auth, plan, release_gates, repo, tree, ca
    from app.db import get_cursor
    uid, _pw = local_auth.create_owner("sam-lee")
    with get_cursor() as cur:
        cur.execute("UPDATE users SET display_name = 'Sam Lee', email = 'sam.lee@example.com' WHERE id = %s", (uid,))
    sf = repo.create_project("storefront", "Storefront", "internal", "system", short_name="storefront", session_roles=list(repo.SESSION_STREAMS))
    ws = repo.create_project("warehouse-scanner", "Warehouse Scanner", "internal", "system", short_name="scanner", session_roles=list(repo.SESSION_STREAMS))
    tree.set_details(sf["id"], "owner", git_remote="https://github.com/northwind-demo/storefront.git")
    tree.set_details(ws["id"], "owner", git_remote="https://github.com/northwind-demo/warehouse-scanner.git")
    with get_cursor() as cur:
        cur.execute("UPDATE projects SET gemini_allowed = true WHERE id = %s", (sf["id"],))
    ids = {}
    for title, body, pr, stream, status, who in TASKS:
        t = repo.create_task(sf["id"], title, body, pr, stream, [], {}, "owner", assignee=who, status=status)
        ids[title] = t["id"]
    t_wallet, t_search, t_email, t_wish, _, t_disc = [ids[t[0]] for t in TASKS[:6]]
    for tid, items, ticked in ((t_wallet, ["Add the wallet buttons to the checkout page", "Hide them on browsers without wallet support", "Send the payment token to the payment API", "Cover it with tests"], 2),
                               (t_search, ["Find where search results are cached", "Clear the entry when a product price changes", "Add a test for a price edit"], 3)):
        repo.add_subtasks(tid, items, "owner")
        with get_cursor() as cur:
            cur.execute("SELECT id FROM subtasks WHERE task_id = %s ORDER BY id", (tid,))
            for r in cur.fetchall()[:ticked]:
                cur.execute("UPDATE subtasks SET done = true WHERE id = %s", (r["id"],))
    w1 = repo.create_task(ws["id"], "Scan a pallet label with the phone camera", "Replace the hand scanner for small deliveries.", "should", "feature", [], {}, "owner", assignee="ai", status="ready")
    w2 = repo.create_task(ws["id"], "Offline mode: queue scans until the wifi returns", "", "could", "feature", [], {}, "owner", assignee="ai", status="backlog")
    # a runner and the job that built the search fix
    with get_cursor() as cur:
        cur.execute("INSERT INTO device_tokens (user_id, account_id, name, mode, token_hash, pubkey, pubkey_fp, expires_at) "
                    "VALUES (%s, %s, 'build-box', 'subscription', 'h', 'k', 'f', now() + interval '1 day') RETURNING id", (uid, sf["id"]))
        dev = cur.fetchone()["id"]
        cur.execute("SELECT id FROM agent_profiles WHERE name = 'builder'")
        prof = cur.fetchone()["id"]
        cur.execute("INSERT INTO jobs (task_id, account_id, user_id, profile_id, device_id, state, approved_at, approved_by, created_at, claimed_at, finished_at, branch, "
                    "finish_outcome, finish_summary, tests_run, summary, next_steps, remaining_work) VALUES (%s, %s, %s, %s, %s, 'done', now(), %s, "
                    "now() - interval '26 minutes', now() - interval '25 minutes', now() - interval '6 minutes', 'ai/search-cache-bust', 'done', %s, %s, %s, '[]', '[]') RETURNING id",
                    (t_search, sf["id"], uid, prof, dev, uid,
                     "Search now drops a product's cached result the moment its price is saved, so shoppers see the new price straight away. "
                     "I added a test that edits a price and searches again.",
                     "38 passed (pytest tests/test_search_cache.py, the full suite)", "Pushed the branch"))
        jid = cur.fetchone()["id"]
        cur.execute("INSERT INTO external_model_use (job_id, task_id, project_id, provider, tool, model, bytes_in, bytes_out, ok, state) VALUES "
                    "(%s, %s, %s, 'gemini', 'second_opinion', 'gemini-2.5-pro', 2140, 1380, true, 'done')", (jid, t_search, sf["id"]))
        cur.execute("INSERT INTO external_model_use (job_id, task_id, project_id, provider, tool, model, bytes_in, bytes_out, ok, state) VALUES "
                    "(%s, %s, %s, 'gemini', 'second_opinion', 'gemini-2.5-pro', 1620, 990, true, 'done')", (jid, t_search, sf["id"]))
        for mins, who, text in ((24, "claude:builder", "Job started. Reading how search caches its results."),
                           (20, "claude:builder", "Found it: the cache key is the product id and nothing clears it on a price edit. Asked Gemini for a second opinion on clearing by key versus a short expiry."),
                           (17, "gemini", "Second opinion: clear the one key when the price is saved, and keep a 10 minute expiry as a safety net."),
                           (9, "claude:builder", "Wrote the fix and a test that edits a price, then searches. All 38 tests pass.")):
            cur.execute("INSERT INTO task_comments (task_id, author, body, created_at) VALUES (%s, %s, %s, now() - make_interval(mins => %s))",
                        (t_search, who, text, mins))
    # a question waiting on the owner
    repo.ask_owner(t_disc, "When two discount codes apply to one order, which rule should win?",
                   "Today only one code works at a time. Stacking needs an order: percentage first, or fixed amount first. Percentage first is the usual choice and gives customers the smaller saving.",
                   ["Percentage first, then fixed amount", "Fixed amount first, then percentage", "Customer gets whichever saves the most"], "builder")
    # the plan across projects
    plan.set_plan([{"task_id": t_wallet, "bucket": "now", "reason": "Wallet payments are the headline of this release."},
                   {"task_id": t_search, "bucket": "now", "reason": "Ready for your review, small and low risk."},
                   {"task_id": t_disc, "bucket": "now", "reason": "Waiting on your answer before work can start."},
                   {"task_id": t_email, "bucket": "next", "reason": "Quick win once the checkout work lands."},
                   {"task_id": t_wish, "bucket": "next", "reason": "Customers keep asking for this."},
                   {"task_id": w1["id"], "bucket": "next", "reason": "Needs the camera permission sorted first."}], [t_wallet, t_search], "Wallets first, then review search.", "system")
    with get_cursor() as cur:   # no "planned by" line: that wording names the planning session, which a demo install does not have
        cur.execute("DELETE FROM global_plan_runs")
    # a merge request: tests green, code review passed, waiting for approval
    sha = "3f9a1c7e5b2d4a60b8c1d9e7f2a4b6c8d0e1f203"
    mr = release_gates.request_merge(access.OWNER_PRINCIPAL, repo.get_project(sf["id"]), "ai/search-cache-bust", sha, job_id=jid)
    release_gates.record_check(mr["id"], "tests", True, f"job:{jid}", "38 passed")
    release_gates.record_check(mr["id"], "audit", True, "code-auditor", "No problems found")
    # the assistant: a short exchange
    conv = ca.create_conversation(uid, path="/storefront/board", project_slug="storefront")
    with get_cursor() as cur:
        for role, text in (("user", "What is waiting on me in Storefront?"),
                           ("assistant", "Two things.\n\n1. Review: the search fix (#2) is built and its tests pass. It is ready for you to check.\n2. Question: #6 Discount codes needs an answer on which rule wins when two codes apply to one order.\n\nWant me to open either?"),
                           ("user", "Which is the quickest?"),
                           ("assistant", "The search fix. The change is small: it clears one cached result when a price is saved, and a test covers it. Checking it should take a couple of minutes.")):
            cur.execute("INSERT INTO ca_messages (conversation_id, user_id, role, content, model) VALUES (%s, %s, %s, %s, %s)",
                        (conv["id"], uid, role, text, "" ))
        cur.execute("UPDATE ca_conversations SET title = 'What is waiting on me in Storefront?' WHERE id = %s", (conv["id"],))
    with get_cursor() as cur:   # last, so nothing newer than the summary makes it "updating"
        cur.execute("UPDATE tasks SET summary_ai = %s, summary_updated_at = now() WHERE id = %s", (Jsonb({"ai": {
            "what": "Search shows the old price for up to an hour after a product is edited.",
            "done": "The fix clears a product's cached result when its price is saved; a test covers it and all 38 tests pass.",
            "left": "Your review, then merge."}, "owner": None, "restore": None}), t_search))
    return {"uid": uid, "search": t_search, "wallet": t_wallet, "conv": conv["id"], "mr": mr["id"]}


def shots(base, ids, cookie):
    from playwright.sync_api import sync_playwright
    chrome = (glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")) or [None])[0]
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=chrome)
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, color_scheme="light")
        ctx.add_cookies([cookie])
        page = ctx.new_page()
        page.route("**/all/tour", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "finished", "step": "", "steps": []})) if r.request.method == "GET" else r.continue_())
        page.route("**/ca/state", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(
            {**json.loads(r.fetch().text()), "online": True, "runners": [{"id": 1, "name": "build-box", "connected": True}]})))

        def go(path, ready, name, full=False):
            page.goto(base + path)
            page.wait_for_selector(ready)
            page.wait_for_timeout(1200)
            page.screenshot(path=os.path.join(OUT, name), full_page=full)
            print("wrote", name)
        go("/storefront/board", ".task-card", "01-project-board.png")
        page.set_viewport_size({"width": 1440, "height": 1900})       # the task window is a long page: show it whole
        page.goto(base + f"/storefront/tasks/{ids['search']}")
        page.wait_for_selector("[data-task-record]", state="attached")
        page.wait_for_timeout(800)
        page.evaluate("document.querySelectorAll('[data-run-last]').forEach(d => d.open = true)")
        page.locator("text=updates from").first.click()
        page.evaluate("document.querySelectorAll('main').forEach(m => m.scrollTop = 0)")
        page.wait_for_timeout(600)
        page.screenshot(path=os.path.join(OUT, "02-task-window.png"))
        print("wrote 02-task-window.png")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(base + "/")
        page.wait_for_selector("text=Waiting on you")
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(OUT, "04-now-plan-and-question.png"), clip={"x": 0, "y": 0, "width": 1440, "height": 840})
        print("wrote 04-now-plan-and-question.png")
        page.set_viewport_size({"width": 1440, "height": 1150})
        go("/storefront/releases", "text=Approve merge", "05-release-merge-approval.png")
        page.set_viewport_size({"width": 1440, "height": 900})
        # the assistant beside the board
        page.goto(base + "/storefront/board")
        page.wait_for_selector(".task-card")
        page.locator(".ca-hdr-btn").click()
        page.wait_for_function("document.documentElement.classList.contains('ca-open')")
        page.wait_for_timeout(800)
        page.locator("text=What is waiting on me in Storefront?").first.click()
        page.wait_for_selector("text=Which is the quickest?")
        page.wait_for_timeout(1200)
        page.screenshot(path=os.path.join(OUT, "03-crewboss-assistant.png"))
        print("wrote 03-crewboss-assistant.png")
        b.close()


def main():
    docker("rm", "-f", "-v", PG_NAME, check=False)
    docker("run", "-d", "--rm", "--name", PG_NAME, "-e", "POSTGRES_PASSWORD=test", "-e", "POSTGRES_DB=shots", "-p", f"127.0.0.1:{PG_PORT}:5432",
           "postgres:16-alpine", "-c", "fsync=off")
    try:
        from app import db
        for _ in range(40):
            try:
                db.wait_for_db(timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(1)
        db.run_migrations()
        ids = seed()
        import uvicorn
        from app import config, local_auth, web_auth
        from app.db import get_cursor
        config.WEB_AUTH, config.AUTH_SETTING, config.OIDC_CLIENT_ID = "required", "local", ""
        config.PUBLIC_URL = f"http://127.0.0.1:{APP_PORT}"
        config.LOCAL_AUTH_KEY_FILE = os.path.join(HOME, "secrets", "local-auth.key")
        config.ORIGIN_HOSTS = tuple(config.ORIGIN_HOSTS) + (f"127.0.0.1:{APP_PORT}",)
        from app.main import app
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=APP_PORT, log_level="error", lifespan="off"))
        threading.Thread(target=srv.run, daemon=True).start()
        for _ in range(200):
            if srv.started:
                break
            time.sleep(0.05)
        with get_cursor(commit=False) as cur:
            cur.execute("SELECT * FROM users WHERE is_owner")
            owner = dict(cur.fetchone())
        token = web_auth.create_local_session(owner, "mfa", ip="127.0.0.1", user_agent="shots")
        base = f"http://127.0.0.1:{APP_PORT}"
        shots(base, ids, {"name": web_auth.session_cookie_name(), "value": token, "url": base})
        srv.should_exit = True
    finally:
        docker("rm", "-f", "-v", PG_NAME, check=False)


if __name__ == "__main__":
    main()
