"""The Run settings popover (the gear beside Run) starts CLOSED on every path to a task (the board's sheet, the list's sheet, the full page, a phone), and opens
only when the gear is clicked (then closes with Close, Escape and a click outside)."""
import pytest

from app import repo, tree


@pytest.fixture
def review_task(seed):
    tree.set_details(seed["a"]["id"], "owner", git_remote="https://github.com/acme/app.git")
    t = repo.create_task(seed["a"]["id"], "Review me", "body", "should", "feature", [], {}, "owner", assignee="owner", status="review")
    return {**seed, "task": t}


def _pop_hidden(page):
    return page.evaluate("(() => { const p = document.querySelector('.tw-pop'); return !!p && getComputedStyle(p).display === 'none'; })()")


def _check_closed_then_gear(page):
    page.wait_for_selector("[data-run-gear]", state="attached")
    page.wait_for_timeout(1500)            # live updates and the board's refresh have had their chance
    assert page.locator(".tw-pop").count() == 1
    assert _pop_hidden(page), "the Run options popover is open before anyone clicked the gear"
    assert page.locator("[data-run-gear]").get_attribute("aria-expanded") == "false"
    page.locator("[data-run-gear]").click()
    page.wait_for_selector(".tw-pop", state="visible")
    assert page.locator("[data-run-gear]").get_attribute("aria-expanded") == "true"
    page.locator(".tw-pop button:has-text('Close')").click()
    page.wait_for_function("getComputedStyle(document.querySelector('.tw-pop')).display === 'none'")
    assert page.locator("[data-run-gear]").get_attribute("aria-expanded") == "false"


@pytest.mark.parametrize("where", ["board", "list", "full"])
def test_the_run_popover_starts_closed_and_opens_with_the_gear(new_page, server, review_task, sign_in, device, where):
    page = new_page(device)
    sign_in(page)
    task = review_task["task"]
    if where == "full":
        page.goto(f"{server}/test-proj/tasks/{task['id']}")
    else:
        page.goto(server + ("/test-proj/board" if where == "board" else "/test-proj/list"))
        opener = (page.locator(f".task-card[data-task-id='{task['id']}']").locator("text=" + task["title"]) if where == "board"
                  else page.locator(f"[data-task='{task['id']}']:visible a.tl-title"))
        opener.first.click()
        page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
    page.shot(f"popover-{where}")
    _check_closed_then_gear(page)
    if where != "full":
        # the cause: closing the sheet and opening THE SAME task again swaps the same id'd popover over its old copy (htmx "settles" its attributes)
        for _ in range(2):
            page.locator("[data-task-sheet-exit]").click()
            page.wait_for_selector("[data-task-sheet]:not(.is-open)", state="attached")
            opener.first.click()
            page.wait_for_selector("[data-task-sheet].is-open [data-task-record]")
            page.wait_for_timeout(600)
            assert _pop_hidden(page), "the Run options popover is open after reopening the same task"
            assert page.locator("[data-run-gear]").get_attribute("aria-expanded") == "false"
        page.shot(f"popover-{where}-reopened")
