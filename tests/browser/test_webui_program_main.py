"""The Main panel loads the saved program when it opens. Each test opens a page of its own, after setting up the saved
program, so it sees the panel open."""

import re

import pytest
import RobotRaconteur as RR
from playwright.sync_api import expect
from pyri.util.variable_storage import new_variable_definition

import pyri_test_util as util


@pytest.fixture
def open_webui(browser, webui_url, pyri_logs, request):
    """A function that opens a new page with the WebUI and waits until it is loaded"""
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    console = []

    def open_page():
        page = context.new_page()
        page.on("console", lambda m: console.append(f"[{m.type}] {m.text}"))
        page.goto(webui_url)
        page.get_by_text("Select a panel above to begin").wait_for(timeout=180000)
        return page

    try:
        yield open_page
    finally:
        (pyri_logs / f"browser_console_{request.node.name}.txt").write_text("\n".join(console), encoding="utf-8")
        context.close()


@pytest.fixture
def saved_program(variable_storage):
    """Keeps the saved program "main" as it was before the test"""

    def read():
        if len(variable_storage.filter_variables("program", "main", [])) == 0:
            return None
        return variable_storage.getf_variable_value("program", "main")

    before = read()
    yield
    if read() is not None:
        variable_storage.delete_variable("program", "main")
    if before is not None:
        _store_program(variable_storage, before.data)


def _store_program(variable_storage, program):
    persistence, _ = util._var_consts(variable_storage)
    variable_storage.add_variable3(
        new_variable_definition(
            RR.RobotRaconteurNode.s,
            variable_storage,
            "program",
            "main",
            "tech.pyri.program_master.PyriProgram",
            RR.VarValue(program, "tech.pyri.program_master.PyriProgram"),
            ["system:program"],
            persistence=persistence["const"],
            doc="integration test",
        ),
        True,
    )


def _open_main(page):
    page.locator(".lm_tab", has_text=re.compile(r"^\s*Main\s*$")).first.click()


def test_main_panel_loads_saved_program(open_webui, variable_storage, program_master, saved_program):
    """The Main panel shows the saved program when it opens, with no unsaved-changes mark"""
    if len(variable_storage.filter_variables("program", "main", [])):
        variable_storage.delete_variable("program", "main")
    _store_program(
        variable_storage, util.make_program(program_master, [("loaded_a", "proc_a"), ("loaded_b", "proc_b")])
    )
    page = open_webui()
    _open_main(page)
    for name in ["loaded_a", "loaded_b"]:
        expect(page.locator("#program_main_panel .card-header:not(.card-body)", has_text=name)).to_be_visible(
            timeout=60000
        )
    expect(page.locator(".lm_tab .lm_title", has_text=re.compile(r"^Main"))).to_have_text("Main")


def test_main_panel_reload_without_saved_program(open_webui, variable_storage, saved_program):
    """With no saved program the Main panel opens empty, and Reload says there is no saved program yet"""
    if len(variable_storage.filter_variables("program", "main", [])):
        variable_storage.delete_variable("program", "main")
    page = open_webui()
    _open_main(page)
    expect(page.locator("#program_main_panel .card-body", has_text="Start")).to_be_visible(timeout=30000)
    page.wait_for_timeout(2000)
    expect(page.locator("#program_main_panel .card-header:not(.card-body)")).to_have_count(0)

    page.locator("#program_main_panel button", has_text="Reload").click()
    dialog = page.locator(".pyri-dialog-alert")
    expect(dialog).to_contain_text('There is no saved program "main" yet', timeout=30000)
    expect(dialog).not_to_contain_text("Traceback")
    dialog.locator(".pyri-dialog-ok").click()
    expect(dialog).to_have_count(0)
