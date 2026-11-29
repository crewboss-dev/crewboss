"""One behaviour for every task link: a click on a task anywhere (Summary's waiting-on-you rows, Home, a CA record link, the jump search) opens the full-screen
task sheet OVER THE CURRENT PAGE: no board page in between, the address bar shows the task, and Back / Esc / the exit button return to the page you were on,
never reloaded and at the same scroll. The href is the real task URL, so a new tab or no script still opens the task."""
import pytest

from app import repo


@pytest.fixture
def waiting(seed):
    t = repo.create_task(seed["a"]["id"], "Needs your review", "body", "should", "feature", [], {}, "owner", assignee="owner", status="review")
    return {**seed, "task": t}


def _opened_in_place(page, server, start, task, click):
    page.goto(server + start)
    page.wait_for_load_state("networkidle")
    page.evaluate("window.__keep = 1; var p = document.getElementById('page'); if (p) p.scrollTop = 40;")
    # the scroll position AT THE MOMENT OF the click (Playwright scrolls the link into view first): that is what Back must return to
    page.evaluate("document.addEventListener('click', () => { window.__y = (document.getElementById('page') || {}).scrollTop; }, true)")
    before = {"path": page.evaluate("location.pathname")}
    navs = []
    page.on("framenavigated", lambda f: navs.append(f.url) if f == page.main_frame else None)
    click()
    page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
    url = f"/test-proj/tasks/{task['id']}"
    assert page.evaluate("location.pathname") == url
    assert page.evaluate("window.__keep") == 1, "the page underneath was reloaded"
    assert not [u for u in navs if "/board" in u], f"a board page came in between: {navs}"
    assert page.inner_text("[data-task-sheet-title]").strip() == task["title"]
    for how in ("back", "escape", "exit"):
        if how == "back":
            page.go_back()
        elif how == "escape":
            page.keyboard.press("Escape")
        else:
            page.locator("[data-task-sheet-exit]").click()
        page.wait_for_selector("[data-task-sheet]:not(.is-open)", state="attached")
        page.wait_for_url(f"**{before['path']}")
        assert page.evaluate("window.__keep") == 1, f"{how}: the page was reloaded"
        assert abs(page.evaluate("(document.getElementById('page') || {}).scrollTop") - page.evaluate("window.__y")) <= 1, f"{how}: scroll moved"
        if how != "exit":
            click()
            page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")


def test_summary_waiting_on_you_opens_the_sheet_in_place(new_page, server, waiting, sign_in, device):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]
    href = f"/test-proj/tasks/{task['id']}"
    page.goto(server + "/test-proj")
    link = page.locator("a[data-review][data-task-link]").first
    assert link.get_attribute("href") == href                           # the real task URL: a new tab or no script opens the task
    _opened_in_place(page, server, "/test-proj", task, lambda: page.locator("a[data-review]").first.click())


def test_home_opens_the_sheet_in_place(new_page, server, waiting, sign_in, device):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]

    def click():
        page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
        page.locator(f"a[data-task-link][href='/test-proj/tasks/{task['id']}']").first.click()
    _opened_in_place(page, server, "/", task, click)


def test_a_ca_record_link_opens_the_sheet_in_place(new_page, server, waiting, sign_in, device):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]

    def click():
        page.evaluate("""(href) => { const m = document.getElementById('ca-msgs'); let a = m.querySelector('a[data-test-link]');
            if (!a) { a = document.createElement('a'); a.setAttribute('data-ca-link', 'record'); a.setAttribute('data-test-link', '1'); a.href = href; a.textContent = 'task'; m.appendChild(a); }
            a.click(); }""", f"/test-proj/tasks/{task['id']}")
    _opened_in_place(page, server, "/test-proj", task, click)


def _stale(page, task, link_href):
    """A link whose URL names the wrong project (a task moved since the link was made) or no project at all (the assistant's /all/ link) still opens the task."""
    def click():
        page.evaluate("""([href]) => { const m = document.getElementById('ca-msgs'); let a = m.querySelector('a[data-test-link]');
            if (!a) { a = document.createElement('a'); a.setAttribute('data-ca-link', 'record'); a.setAttribute('data-test-link', '1'); m.appendChild(a); }
            a.setAttribute('href', href); a.textContent = 'task'; a.click(); }""", [link_href])
    return click


@pytest.mark.parametrize("which", ["wrong-project", "all"])
def test_a_link_naming_the_wrong_project_still_opens_the_task_in_the_sheet(new_page, server, waiting, sign_in, device, which):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]
    href = f"/other-proj/tasks/{task['id']}" if which == "wrong-project" else f"/all/tasks/{task['id']}"
    page.goto(server + "/test-proj")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.__keep = 1")
    _stale(page, task, href)()
    page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
    assert page.evaluate("location.pathname") == f"/test-proj/tasks/{task['id']}"
    assert page.inner_text("[data-task-sheet-title]").strip() == task["title"]
    assert page.evaluate("window.__keep") == 1, "the page underneath was reloaded"


def test_home_activity_link_to_a_moved_task_opens_the_sheet(new_page, server, waiting, sign_in, device):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]
    page.goto(server + "/")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.__keep = 1; document.querySelectorAll('details').forEach(d => d.open = true);")
    link = page.locator(f"a[data-task-link][href$='/tasks/{task['id']}']").first
    link.evaluate("(a, id) => a.setAttribute('href', '/other-proj/tasks/' + id)", task["id"])      # the task was moved: the row still names the old project
    link.click()
    page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
    assert page.evaluate("location.pathname") == f"/test-proj/tasks/{task['id']}"
    assert page.evaluate("window.__keep") == 1


def test_a_jump_result_opens_the_sheet_and_the_jump_panel_closes(new_page, server, waiting, sign_in, device):
    page = new_page(device)
    sign_in(page)
    task = waiting["task"]
    page.goto(server + "/test-proj")
    page.wait_for_load_state("networkidle")
    page.keyboard.press("/")
    box = page.locator("[data-jump-input-phone]" if device == "phone" else "[data-jump-input]").first
    box.fill(task["title"])
    result = page.locator(f"[data-jump-result][href$='/tasks/{task['id']}']")
    result.wait_for(state="visible")
    result.click()
    page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
    assert page.locator("[data-jump]").is_hidden(), "the jump panel is still open over the sheet"
    page.locator("[data-task-sheet] .cb-close").click()
    page.wait_for_selector("[data-task-sheet]:not(.is-open)", state="attached")
    page.wait_for_timeout(400)
    assert page.locator("[data-jump]").is_hidden() and page.locator("[data-task-sheet].is-open").count() == 0
    assert page.evaluate("location.pathname") == "/test-proj"
