"""The WebUI shows a message box with the error details when it cannot start, instead of the loading screen forever.
The failures are made by changing the server's responses in the browser (Playwright routes)."""

import json
import re

import pytest
from playwright.sync_api import expect


@pytest.fixture
def page(browser, webui_url, pyri_logs, request):
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()
    console = []
    page.on("console", lambda m: console.append(f"[{m.type}] {m.text}"))
    page.screenshot_path = pyri_logs / f"load_error_{request.node.name}.png"
    try:
        yield page
    finally:
        (pyri_logs / f"browser_console_{request.node.name}.txt").write_text("\n".join(console), encoding="utf-8")
        context.close()


def expect_load_error(page, title, details, timeout=60000):
    box = page.locator("#pyri-load-error")
    expect(box).to_be_visible(timeout=timeout)
    expect(box.get_by_role("heading")).to_have_text(title)
    expect(box.locator(".pyri-load-error-details")).to_contain_text(details)
    expect(box.get_by_role("button", name="Reload")).to_be_focused()
    # The spinner is hidden: the page is not still loading
    expect(page.locator("#loading_spinner")).to_be_hidden()
    page.screenshot(path=page.screenshot_path)
    return box


def test_config_error(page, webui_url):
    page.route("**/config", lambda route: route.fulfill(status=500, body="Internal Server Error"))
    page.goto(webui_url)
    expect_load_error(page, "Loading the WebUI configuration failed", "HTTP 500")


def test_wheel_error(page, webui_url):
    page.route(re.compile(r".*/wheels/pyri_common-.*\.whl$"), lambda route: route.fulfill(status=404, body="Not Found"))
    page.goto(webui_url)
    expect_load_error(page, "Loading the Python packages failed", "pyri_common")


def _change_config(page, change):
    def handle(route):
        response = route.fetch()
        config = response.json()
        change(config)
        route.fulfill(response=response, body=json.dumps(config))

    page.route("**/config", handle)


def test_python_startup_error(page, webui_url):
    """An exception in the WebUI's Python startup shows the Python traceback"""
    _change_config(page, lambda config: config.pop("device_manager_url"))
    page.goto(webui_url)
    box = expect_load_error(page, "Starting the WebUI failed", "KeyError: 'device_manager_url'")
    expect(box.locator(".pyri-load-error-details")).to_contain_text("Traceback (most recent call last)")
    # The test setup's static data directory matches the installed packages: no note about it
    expect(box.locator(".pyri-load-error-note")).to_have_count(0)


def test_stale_browser_packages(page, webui_url):
    """When the static data directory doesn't match the installed packages, the error box says so, with the fix"""

    def change(config):
        config.pop("device_manager_url")
        config["install_changes"] = ["pyri-common changed from version 0.4.0 to 0.5.0"]

    _change_config(page, change)
    page.goto(webui_url)
    box = expect_load_error(page, "Starting the WebUI failed", "KeyError: 'device_manager_url'")
    note = box.locator(".pyri-load-error-note")
    expect(note).to_contain_text("run pyri-webui-install")
    expect(note).to_contain_text("pyri-common changed from version 0.4.0 to 0.5.0")


def test_no_device_manager(page, webui_url):
    """pyri-core not running: the device manager cannot be reached"""
    _change_config(
        page, lambda config: config.update(device_manager_url="rr+tcp://localhost:59999?service=device_manager")
    )
    console = []
    page.on("console", lambda m: console.append(m.text))
    page.goto(webui_url)
    expect_load_error(
        page, "Starting the WebUI failed", "Could not connect to the devices states service", timeout=120000
    )
    # The panels wait quietly for devices the device manager hasn't reported: no "Subscription not found" tracebacks
    assert not [m for m in console if "Subscription not found" in m]


def test_copy_details(page, webui_url):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.route("**/config", lambda route: route.fulfill(status=500, body="Internal Server Error"))
    page.goto(webui_url)
    box = expect_load_error(page, "Loading the WebUI configuration failed", "HTTP 500")
    box.get_by_role("button", name="Copy details").click()
    expect(box.get_by_role("button", name="Copied")).to_be_visible()
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.startswith("Loading the WebUI configuration failed") and "HTTP 500" in copied
