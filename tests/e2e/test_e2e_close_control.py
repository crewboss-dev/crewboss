"""ONE close control on the task sheet and on the assistant (CA) drawer: the same shared control (class cb-close: the x and the word Close), one per header, in the
same place on a desktop and a phone, 44 px high on a phone. It closes the sheet / drawer, and focus goes back to what opened it. Esc and Back still work."""
import pytest

from app import repo



def open_ca(page, device):
    page.locator("#ca-btn" if device == "phone" else ".ca-hdr-btn").click()
    page.wait_for_function("document.documentElement.classList.contains('ca-open')")


@pytest.fixture
def one_task(seed):
    return seed["t2"]


def _open_sheet(page, server, task):
    page.goto(server + "/test-proj/board")
    page.locator(f".task-card[data-task-id='{task['id']}']").locator("text=" + task["title"]).first.click()
    page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")


def _controls(page, scope):
    return page.evaluate("""(scope) => Array.from(document.querySelector(scope).querySelectorAll('button, a')).filter(e =>
        /close|back/i.test((e.getAttribute('aria-label') || '') + ' ' + e.textContent) && !/Open the full page|Back to the task/i.test(e.getAttribute('aria-label') || ''))
        .map(e => ({label: e.getAttribute('aria-label'), text: e.textContent.trim(), cls: e.className, h: e.getBoundingClientRect().height, visible: !!e.offsetParent}))""", scope)


def test_the_task_sheet_has_one_close_control_and_it_closes(new_page, server, one_task, device):
    page = new_page(device)
    _open_sheet(page, server, one_task)
    page.shot("sheet")
    ctl = _controls(page, "[data-task-sheet] .task-sheet-bar")
    assert len(ctl) == 1, ctl
    assert ctl[0]["label"] == "Close" and ctl[0]["text"] == "Close" and "cb-close" in ctl[0]["cls"]
    assert page.locator("[data-task-sheet-no]").text_content().strip() == f"Task #{one_task['id']}"
    if device == "phone":
        assert ctl[0]["h"] >= 44
    page.locator("[data-task-sheet] .cb-close").click()
    page.wait_for_selector("[data-task-sheet]:not(.is-open)", state="attached")
    assert page.evaluate("document.activeElement && (document.activeElement.closest('.task-card') || {}).dataset ? document.activeElement.closest('.task-card').dataset.taskId : ''") == str(one_task["id"]), \
        "focus did not go back to the card that opened the sheet"


def test_the_ca_drawer_has_the_same_one_close_control_and_it_closes(new_page, server, one_task, sign_in, device):
    page = new_page(device)
    sign_in(page)
    page.goto(server + "/test-proj/board")
    opener = "#ca-btn" if device == "phone" else ".ca-hdr-btn"
    open_ca(page, device)
    page.wait_for_timeout(600)         # the drawer has finished sliding in
    page.shot("ca")
    ctl = _controls(page, "#ca-drawer .ca-head")
    assert len(ctl) == 1, ctl
    assert ctl[0]["label"] == "Close" and ctl[0]["text"] == "Close" and "cb-close" in ctl[0]["cls"]
    if device == "phone":
        assert ctl[0]["h"] >= 44
    # the same control as the sheet's: same class, and the same look (colour, size, radius) as one in the task sheet
    page.locator("#ca-drawer .cb-close").click()
    page.wait_for_function("!document.documentElement.classList.contains('ca-open')")
    assert page.evaluate("(sel) => document.activeElement === document.querySelector(sel)", opener), "focus did not go back to the button that opened the assistant"


def test_the_two_close_controls_look_the_same(new_page, server, one_task, sign_in, device):
    page = new_page(device)
    sign_in(page)
    _open_sheet(page, server, one_task)
    look = "(sel) => { const e = document.querySelector(sel); const c = getComputedStyle(e); return [c.fontSize, c.fontWeight, c.borderRadius, c.minHeight, c.color].join('|'); }"
    sheet = page.evaluate(look, "[data-task-sheet] .cb-close")
    page.locator("[data-task-sheet] .cb-close").click()
    page.wait_for_selector("[data-task-sheet]:not(.is-open)", state="attached")
    open_ca(page, device)
    assert page.evaluate(look, "#ca-drawer .cb-close") == sheet
