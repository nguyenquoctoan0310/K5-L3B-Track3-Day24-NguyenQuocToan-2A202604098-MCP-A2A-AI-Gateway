"""Demo bonus 1: review 3 cases and flag 1 in the dev host, saving screenshots.

python -m advanced.case_review.dev_host          # terminal 1
python -m advanced.demo.capture_mcp_apps         # terminal 2 (needs playwright + Edge)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HOST = "http://127.0.0.1:8020/"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "report/individual/img")
REVIEW = ["L3A_MOCK_021", "L3A_MOCK_007", "L3A_MOCK_004"]
FLAG_CASE, FLAG_REASON = "L3A_MOCK_004", "NEEDS_HUMAN_APPROVAL"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1100, "height": 900})
        page.goto(HOST)
        page.wait_for_function("document.querySelectorAll('#case option').length > 0")
        for i, case_id in enumerate(REVIEW, 1):
            page.evaluate(f"window.__host.review('{case_id}')")
            app = page.frame_locator("#app")
            app.locator("#case-id").filter(has_text=case_id).wait_for()
            page.wait_for_timeout(400)
            if case_id == FLAG_CASE:
                app.locator("#reason").select_option(FLAG_REASON)
                app.locator("#flag-btn").click()
                app.locator("#status").filter(has_text="đánh dấu").wait_for()
                page.wait_for_timeout(300)
            name = OUT / f"mcp-apps-{i}-{case_id}.png"
            # full_page=True clips iframe content in Edge; grow the viewport to the page instead.
            height = page.evaluate("document.documentElement.scrollHeight")
            page.set_viewport_size({"width": 1100, "height": height})
            page.wait_for_timeout(300)
            page.screenshot(path=str(name))
            page.set_viewport_size({"width": 1100, "height": 900})
            print("saved", name)
        browser.close()


if __name__ == "__main__":
    main()
