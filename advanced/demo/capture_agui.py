"""Demo bonus 2: investigate cases on a 5%-fault server until a retry shows, then chat.

day24 mock-server --fault-rate 0.05      # terminal 1
python -m advanced.agui                  # terminal 2
python -m advanced.demo.capture_agui     # terminal 3 (needs `pip install playwright` + Edge)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

APP = "http://127.0.0.1:8010/"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "report/individual/img")
CANDIDATES = [
    "L3A_MOCK_021",
    "L3A_MOCK_022",
    "L3A_MOCK_046",
    "L3A_MOCK_063",
    "L3A_MOCK_092",
    "L3A_MOCK_094",
    "L3A_MOCK_013",
    "L3A_MOCK_008",
    "L3A_MOCK_047",
    "L3A_MOCK_015",
]
QUESTIONS = [
    "Hoàn bao nhiêu?",
    "Ai chịu trách nhiệm?",
    "Có xung đột dữ liệu không?",
    "Bằng chứng nào?",
]


def shoot(page, name: str) -> None:
    height = max(900, page.evaluate("document.documentElement.scrollHeight"))
    page.set_viewport_size({"width": 1400, "height": height})
    page.wait_for_timeout(250)
    page.screenshot(path=str(OUT / name))
    print("saved", OUT / name)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        chosen = None
        for case_id in CANDIDATES:
            page.goto(f"{APP}?case={case_id}")
            page.wait_for_function("document.querySelectorAll('#case option').length > 0")
            page.select_option("#case", case_id)
            page.evaluate("window.__agui.investigate()")
            page.wait_for_function(
                "['done','error'].includes(document.getElementById('status').textContent)",
                timeout=120_000,
            )
            failed = int(page.inner_text("#n-failed"))
            print(case_id, page.inner_text("#status"), "failed attempts:", failed)
            if failed > 0:
                chosen = case_id
                break
        if chosen is None:
            print("no retry observed in", len(CANDIDATES), "cases; keeping the last run")
        shoot(page, "agui-1-timeline.png")
        for q in QUESTIONS:
            before = page.locator(".msg.assistant").count()
            page.evaluate(f"window.__agui.ask({q!r})")
            page.wait_for_function(f"document.querySelectorAll('.msg.assistant').length > {before}")
            page.wait_for_timeout(200)
        shoot(page, "agui-2-chat.png")
        browser.close()


if __name__ == "__main__":
    main()
