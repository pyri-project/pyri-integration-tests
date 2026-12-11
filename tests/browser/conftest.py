"""Fixtures for the WebUI tests: the WebUI in Chromium, with Playwright.

The tests need pyri-webui-server (pyri-core starts it), Playwright with Chromium, and a WebUI static data directory set
up by pyri-webui-install, given by PYRI_WEBUI_STATIC_DATA_DIR. They are skipped otherwise.
"""

import importlib.util
import os
import time
import urllib.request

import pytest

if (
    importlib.util.find_spec("playwright") is None
    or importlib.util.find_spec("pyri.webui_server") is None
    or not os.environ.get("PYRI_WEBUI_STATIC_DATA_DIR")
):
    pytest.skip(
        "The WebUI tests need Playwright, pyri-webui-server and PYRI_WEBUI_STATIC_DATA_DIR", allow_module_level=True
    )

WEBUI_URL = "http://localhost:8000/"


@pytest.fixture(scope="session")
def webui_url(pyri_core):
    """The WebUI, once pyri-core's webui_server is up"""
    t_end = time.monotonic() + 90
    while True:
        try:
            with urllib.request.urlopen(WEBUI_URL + "config", timeout=5) as f:
                if f.status == 200:
                    return WEBUI_URL
        except Exception:
            if time.monotonic() > t_end:
                raise
        time.sleep(1)


@pytest.fixture(scope="module")
def webui(browser, webui_url, pyri_logs, request):
    """A page with the WebUI loaded (Pyodide started and the panels shown). Shared by the tests of a module.

    page_errors: uncaught JavaScript errors. console_messages: the console messages, "[type] text". The browser
    console goes to browser_console_<module>.txt in the logs."""
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()
    console = []
    page.page_errors = []
    page.console_messages = console
    page.on("console", lambda m: console.append(f"[{m.type}] {m.text}"))
    page.on("pageerror", lambda e: (page.page_errors.append(str(e)), console.append(f"[pageerror] {e}")))
    try:
        page.goto(webui_url)
        page.get_by_text("Select a panel above to begin").wait_for(timeout=180000)
        yield page
    finally:
        log_name = f"browser_console_{request.module.__name__.rsplit('.', 1)[-1]}.txt"
        (pyri_logs / log_name).write_text("\n".join(console), encoding="utf-8")
        context.close()


@pytest.fixture(autouse=True)
def close_leftover_dialogs(request):
    """After a test that uses the shared WebUI page, cancel the in-page dialogs it left open (a failed test stops
    halfway through one): their backdrop takes the clicks of every test after it"""
    yield
    if "webui" not in request.fixturenames:
        return
    page = request.getfixturevalue("webui")
    backdrops = page.locator(".pyri-dialog-backdrop")
    try:
        for _ in range(10):
            if backdrops.count() == 0:
                return
            backdrops.last.locator(".pyri-dialog-cancel, .pyri-dialog-ok").first.click(timeout=5000)
            page.wait_for_timeout(200)
    except Exception:
        pass
    # A dialog that doesn't close: take it out of the page
    page.evaluate("() => document.querySelectorAll('.pyri-dialog-backdrop').forEach((e) => e.remove())")
