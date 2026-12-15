"""Test panelu w prawdziwej przeglądarce: każda zakładka, błędy JS, odpowiedzi HTTP ≥ 400.
Serwer musi działać (uv run python -m gyvt). Uruchomienie:
    uv run --with playwright python tools/ui_smoke.py [ścieżka_do_chrome]
"""
import sys
from playwright.sync_api import sync_playwright

TABS = ["Udziały", "Nagrania", "Kolejka", "Archiwum docelowe", "Diagnostyka"]
problems = []
with sync_playwright() as p:
    kw = {"executable_path": sys.argv[1]} if len(sys.argv) > 1 else {}
    b = p.chromium.launch(args=["--no-sandbox"], **kw)
    pg = b.new_page(viewport={"width": 1500, "height": 1000})
    pg.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
    pg.on("pageerror", lambda e: problems.append(f"JS: {e}"))
    pg.on("response", lambda r: problems.append(f"HTTP {r.status} {r.url}") if r.status >= 400 else None)
    pg.goto("http://127.0.0.1:8765/")
    pg.wait_for_timeout(1500)
    for t in TABS:
        pg.locator("nav >> text=" + t).first.click()
        pg.wait_for_timeout(1000)
        pg.screenshot(path=f"ui_smoke_{TABS.index(t) + 1}.png", full_page=True)
    b.close()
print("\n".join(problems) or "OK – bez błędów JS i HTTP")
sys.exit(1 if problems else 0)
