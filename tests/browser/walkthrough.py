"""Drive the running demo in a real browser, then save the README screenshots.

Not collected by pytest: it needs Chrome and the Docker demo. See docs/DEMO.md.
"""

import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def act(page: Page, button: str, version: int) -> None:
    page.locator("#" + button).click()
    expect(page.get_by_text(f"Version {version}")).to_be_visible()


def choose(page: Page, name: str) -> None:
    page.locator("#pick").click()
    page.get_by_text(name, exact=True).last.click()


def main(out: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://127.0.0.1:8050")
        page.locator(".metrics").wait_for()

        # Nothing may look like a win while the experiment is still running.
        expect(page.locator(".effect.good")).to_have_count(0)
        expect(page.locator(".effect.neutral")).to_have_count(2)

        # A stale tab must be told about the conflict, not overwrite the change.
        stale = browser.new_page()
        stale.goto("http://127.0.0.1:8050")
        stale.locator(".metrics").wait_for()
        act(page, "stop", 3)
        stale.locator("#stop").click()
        expect(stale.get_by_text("Conflict.")).to_be_visible()
        stale.close()

        # Attribution windows in the demo last 30 seconds.
        page.wait_for_timeout(32_000)
        page.locator("#refresh").click()
        expect(page.get_by_text("Finished", exact=True)).to_be_visible()
        expect(page.get_by_text("new vs control · Improvement")).to_have_count(1)
        expect(page.get_by_text("new vs control · Inconclusive")).to_have_count(1)
        page.wait_for_timeout(1_000)
        page.screenshot(path=out / "healthy.png", full_page=True)

        choose(page, "missing-exposures")
        expect(page.get_by_text("Untrustworthy", exact=True)).to_be_visible()
        expect(page.locator(".effect.bad")).to_have_count(2)
        page.wait_for_timeout(1_000)
        page.screenshot(path=out / "broken.png", full_page=True)

        page.locator("#base").fill("30")
        page.locator("#lift").fill("20")
        expect(page.get_by_text("Needs 1,926 users")).to_be_visible()
        page.locator("#name").fill("walkthrough")
        page.locator("#create").click()
        expect(page.get_by_text("Version 1")).to_be_visible()
        expect(page.get_by_text("0/1,926")).to_be_visible()
        for version, button in enumerate(
            ("start", "ramp", "pause", "start", "stop"), 2
        ):
            act(page, button, version)
        browser.close()
        assert not errors, errors
    print(
        "walkthrough passed: plan, create, start, ramp, pause, resume, stop, conflict"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
