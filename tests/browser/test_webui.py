"""End-to-end tests of the WebUI in Chromium: the WebUI's Python code runs in Pyodide in the browser and talks to the
PyRI services and the simulator through Robot Raconteur"""

import json
import re
import time

import numpy as np
from playwright.sync_api import expect

import pyri_test_util as util

PANELS = ["Welcome", "Devices", "Procedures", "Globals", "Output", "Main", "Jogging", "Cameras"]


def open_panel(page, name):
    """Click the panel's tab. When the open tabs don't fit the tab bar (tests leave editors open), Golden Layout moves
    the rest into its tab dropdown: open the dropdown for it."""
    pattern = re.compile(f"^\\s*{re.escape(name)}\\s*$")
    page.locator(".lm_tab", has_text=pattern).first.wait_for(state="attached", timeout=60000)
    tab = page.locator(".lm_tab:visible", has_text=pattern)
    if tab.count() == 0:
        page.locator(".lm_tabdropdown:visible").first.click()
    tab.first.click()


def visible_button(page, name):
    return page.locator("button:visible", has_text=re.compile(f"^\\s*{re.escape(name)}\\s*$")).first


def answer_prompt(page, answer, delay_ms=0):
    """Answer the WebUI's in-page prompt dialog (pyri.webui_browser.dialogs)"""
    dialog = page.locator(".pyri-dialog-prompt")
    expect(dialog).to_be_visible(timeout=30000)
    if delay_ms:
        page.wait_for_timeout(delay_ms)
    dialog.locator(".pyri-dialog-input").fill(answer)
    dialog.locator(".pyri-dialog-ok").click()
    expect(dialog).to_have_count(0)


def answer_picker(page, name, listed=True, screenshot=None):
    """Answer the WebUI's name picker (dialogs.select_name): click the listed name, or type a new one. screenshot: a
    path for a screenshot of the picker with the name selected"""
    dialog = page.locator(".pyri-dialog-select")
    expect(dialog).to_be_visible(timeout=30000)
    if listed:
        item = dialog.locator(f'.pyri-dialog-select-item[data-name="{name}"]')
        expect(item).to_be_visible(timeout=30000)
        item.click()
        expect(dialog.locator(".pyri-dialog-input")).to_have_value(name)
        if screenshot:
            page.screenshot(path=screenshot)
    else:
        dialog.locator(".pyri-dialog-input").fill(name)
    dialog.locator(".pyri-dialog-ok").click()
    expect(dialog).to_have_count(0)


def answer_form_select(page, field, value):
    """Choose value in the select field of the WebUI's in-page form dialog, and press OK"""
    dialog = page.locator(".pyri-dialog-form")
    expect(dialog).to_be_visible(timeout=30000)
    dialog.locator(f".pyri-dialog-field-{field} select").select_option(value)
    dialog.locator(".pyri-dialog-ok").click()
    expect(dialog).to_have_count(0)


def editor_frame(page, html_name):
    """The newest editor iframe (pyri_editor.html or pyri_blockly_workspace.html)"""

    def find():
        frames = [f for f in page.frames if f.url.endswith(html_name)]
        return frames[-1] if frames else None

    frame = None
    for _ in range(100):
        frame = find()
        if frame is not None:
            break
        page.wait_for_timeout(200)
    assert frame is not None, f"No {html_name} frame"
    return frame


def editor_frame_with(page, html_name, ready_js, content_js, timeout_ms=60000):
    """The editor iframe (pyri_editor.html or pyri_blockly_workspace.html) whose content_js is true, such as the one
    of a procedure, when other tests have left editors open"""
    t_end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < t_end:
        for f in reversed([f for f in page.frames if f.url.endswith(html_name)]):
            try:
                if f.evaluate(f"() => !!({ready_js}) && !!({content_js})"):
                    return f
            except Exception:
                pass  # Still loading
        page.wait_for_timeout(200)
    raise AssertionError(f"No {html_name} frame with {content_js}")


def test_webui_loads(webui):
    for name in PANELS:
        expect(webui.locator(".lm_tab", has_text=name).first).to_be_visible()
    assert webui.page_errors == []


def test_devices_panel(webui, sim_devices):
    """PyRI's services are quiet devices: the Devices panel hides them while they are ready, until Show quiet"""
    open_panel(webui, "Devices")
    table = webui.locator("#device_list_table tbody")
    expect(table.locator("tr", has_text="ur5e_robot")).to_have_count(1, timeout=30000)
    # The table's toolbar buttons have Font Awesome icons (bootstrap-table guessed Bootstrap 5's, which aren't loaded)
    for button in ("toggle", "clearSearch"):
        expect(webui.locator(f"#active_devices_table button[name={button}] i.fa")).to_have_count(1)
    for name in ["variable_storage", "sandbox", "robotics_motion"]:
        expect(table.get_by_text(name, exact=True)).to_have_count(0, timeout=30000)
    show_quiet = webui.locator("#active_devices_table .pyri-show-quiet")
    show_quiet.click()
    try:
        for name in ["variable_storage", "sandbox", "robotics_motion"]:
            expect(table.get_by_text(name, exact=True).first).to_be_visible(timeout=30000)
        expect(table.locator("tr", has_text="variable_storage")).to_contain_text("display:quiet")
    finally:
        show_quiet.click()
    expect(table.get_by_text("variable_storage", exact=True)).to_have_count(0, timeout=30000)


def test_devices_panel_edit_tags(webui, sim_devices, variable_storage):
    """Edit Tags in the Devices panel: display:quiet hides the ready camera"""
    open_panel(webui, "Devices")
    row = webui.locator("#device_list_table tbody tr", has_text="ur5e_cell_camera")
    expect(row.locator(".device_status_text_ready")).to_have_count(1, timeout=30000)
    try:
        row.locator(".device_list_tags").click()
        answer_prompt(webui, "system:active_device display:quiet")
        expect(row).to_have_count(0, timeout=30000)
        assert "display:quiet" in variable_storage.getf_variable_tags("device_manager", "camera")
    finally:
        if "display:quiet" in variable_storage.getf_variable_tags("device_manager", "camera"):
            variable_storage.update_variable_tags("device_manager", "camera", ["display:quiet"], [])
    expect(row).to_have_count(1, timeout=30000)


def test_devices_panel_status(webui, sim_devices):
    """The Devices panel fills in each device's name, types and status after it adds the row"""
    open_panel(webui, "Devices")
    row = webui.locator("#device_list_table tbody tr", has_text="ur5e_robot")
    expect(row).to_have_count(1, timeout=30000)
    expect(row.locator(".device_status_text_ready")).to_have_count(1, timeout=30000)
    expect(row).to_contain_text("Robot", timeout=30000)


def test_devices_panel_rebuild_keeps_status(webui, sim_devices):
    """Rebuilding the Devices table (here by Show quiet) does not show the ready devices "disconnected" for an update"""
    open_panel(webui, "Devices")
    table = webui.locator("#device_list_table tbody")
    for name in util.SIM_DEVICES.values():
        row = table.locator("tr", has_text=name)
        expect(row.locator(".device_status_text_ready")).to_have_count(1, timeout=30000)
    # Record any sim device row shown not ready while the table is rebuilt
    table.evaluate(
        """(tbody, names) => {
            window.pyri_test_status_flash = [];
            const check = () => {
                for (const tr of tbody.querySelectorAll("tr")) {
                    if (names.some(n => tr.textContent.includes(n)) && !tr.querySelector(".device_status_text_ready")) {
                        window.pyri_test_status_flash.push(tr.textContent);
                    }
                }
            };
            window.pyri_test_status_observer = new MutationObserver(check);
            window.pyri_test_status_observer.observe(tbody, {childList: true, subtree: true, characterData: true,
                                                             attributes: true});
        }""",
        list(util.SIM_DEVICES.values()),
    )
    show_quiet = webui.locator("#active_devices_table .pyri-show-quiet")
    show_quiet.click()
    try:
        expect(table.get_by_text("variable_storage", exact=True).first).to_be_visible(timeout=30000)
    finally:
        show_quiet.click()
    expect(table.get_by_text("variable_storage", exact=True)).to_have_count(0, timeout=30000)
    webui.wait_for_timeout(1500)
    flashes = webui.evaluate(
        "() => { window.pyri_test_status_observer.disconnect(); return window.pyri_test_status_flash; }"
    )
    assert flashes == []


def test_program_main_highlight(webui):
    """The Main panel highlights the program's current step (the start marker, before the program runs) from the
    program master state"""
    open_panel(webui, "Main")
    start = webui.locator("#program_main_panel .card-body", has_text="Start").first
    expect(start).to_have_class(re.compile(r"\bbg-(info|success|warning|danger)\b"), timeout=30000)


def assert_modal_in_window(page, modal):
    """The whole dialog modal, its buttons included, is in the window, once its fade in is over"""
    page.wait_for_function(
        "d => d.classList.contains('show') && getComputedStyle(d.querySelector('.modal-dialog')).transform == 'none'",
        arg=modal.element_handle(),
        timeout=30000,
    )
    content, footer, page_height = modal.evaluate(
        """m => [m.querySelector('.modal-content').getBoundingClientRect().toJSON(),
                 m.querySelector('.modal-footer').getBoundingClientRect().toJSON(), window.innerHeight]"""
    )
    for name, box in (("dialog", content), ("buttons", footer)):
        assert box["top"] >= 0 and box["bottom"] <= page_height, f"{name} {box} outside {page_height}"
    assert footer["bottom"] <= content["bottom"] + 1, f"buttons {footer} below {content}"


def assert_body_scrolls_once(modal, overflows=True):
    """The dialog's body has one scroller (none allowed if not overflows), which lies in the body: scrolled to its
    end, the last row is in the body. Nested scrollers cut the inner one off, so the mouse wheel could not reach the last rows"""
    result = modal.evaluate(
        """m => {
            const body = m.querySelector('.modal-body');
            const scrollers = [...body.querySelectorAll('*')].filter(e => {
                const o = getComputedStyle(e).overflowY;
                return (o == 'auto' || o == 'scroll') && e.scrollHeight > e.clientHeight + 1;
            });
            const out = {count: scrollers.length, body: body.getBoundingClientRect().toJSON()};
            if (scrollers.length == 1) {
                const s = scrollers[0];
                s.scrollTop = s.scrollHeight;
                out.scroller = s.getBoundingClientRect().toJSON();
                const rows = s.querySelectorAll('tbody tr');
                out.last_row = rows[rows.length - 1].getBoundingClientRect().toJSON();
                s.scrollTop = 0;
            }
            return out;
        }"""
    )
    if not overflows and result["count"] == 0:
        return
    assert result["count"] == 1, f"{result['count']} scrollers in the dialog body"
    body = result["body"]
    for name in ("scroller", "last_row"):
        box = result[name]
        assert box["top"] >= body["top"] - 1 and box["bottom"] <= body["bottom"] + 1, f"{name} {box} outside {body}"


def test_add_device(webui, pyri_core):
    """Add the simulator's gripper with the Add Device dialog"""
    if "tool" in {d.nickname for d in pyri_core.getf_active_devices()}:
        pyri_core.remove_device("tool")
    open_panel(webui, "Devices")
    visible_button(webui, "Add Device").click()
    row = webui.locator("#add-device-modal tr", has_text="ur5e_gripper")
    expect(row).to_be_visible(timeout=60000)
    assert_modal_in_window(webui, webui.locator("#add-device-modal"))
    # PyRI's services (pyri.quiet) are listed only with Show quiet
    quiet_row = webui.locator("#add-device-modal tr", has_text="pyri_sandbox")
    expect(quiet_row).to_have_count(0)
    show_quiet = webui.locator("#add-device-modal .pyri-add-device-show-quiet")
    show_quiet.click()
    expect(quiet_row.first).to_be_visible(timeout=30000)
    expect(quiet_row.first).to_contain_text("pyri.quiet")
    # The long list scrolls in the dialog, to its last row
    assert_body_scrolls_once(webui.locator("#add-device-modal"))
    show_quiet.click()
    expect(quiet_row).to_have_count(0, timeout=30000)
    row.locator(".device_panel_add_device").click()
    answer_prompt(webui, "tool")
    util.wait_for(
        lambda: "tool" in {d.nickname for d in pyri_core.getf_active_devices()},
        timeout=30,
        message="the device was not added",
    )
    expect(webui.get_by_text("ur5e_gripper", exact=True).first).to_be_visible(timeout=30000)


def _active_nicknames(device_manager):
    return {d.nickname for d in device_manager.getf_active_devices()}


def test_add_raw_service(webui, pyri_core, raw_service):
    """Add Device → Services lists the raw services (not devices); one is added by its row, and the devices list shows
    its service name as the device name"""
    open_panel(webui, "Devices")
    visible_button(webui, "Add Device").click()
    modal = webui.locator("#add-device-modal")
    # The raw service is not a device
    expect(modal.locator("tr", has_text="ur5e_gripper").first).to_be_visible(timeout=60000)
    expect(modal.locator("tr", has_text=util.RAW_SERVICE_NAME)).to_have_count(0)
    modal.locator(".pyri-add-device-mode-services").click()
    row = modal.locator(".pyri-add-service-table tr", has_text=util.RAW_SERVICE_NAME)
    expect(row.first).to_be_visible(timeout=60000)
    expect(row.first).to_contain_text(util.RAW_SERVICE_TYPE)
    # The devices are listed with the services, marked
    expect(modal.locator(".pyri-add-service-table tr", has_text="ur5e_gripper").first).to_contain_text("device")
    row.first.locator(".device_panel_add_service").click()
    answer_prompt(webui, "it_web_raw")
    try:
        util.wait_for(
            lambda: "it_web_raw" in _active_nicknames(pyri_core), timeout=30, message="the raw service was not added"
        )
        assert pyri_core.getf_device_info("it_web_raw").device is None
        # The device name of a raw service is its service name
        expect(exact_cell(webui, util.RAW_SERVICE_NAME).first).to_be_visible(timeout=60000)
    finally:
        pyri_core.remove_device("it_web_raw")
    # Back to the devices, for the other tests
    visible_button(webui, "Add Device").click()
    modal.locator(".pyri-add-device-mode-devices").click()
    expect(modal.locator("tr", has_text="ur5e_gripper").first).to_be_visible(timeout=60000)
    visible_button(webui, "Close").click()


def test_add_by_url(webui, pyri_core, raw_service):
    """Add Device → Add by URL: the device manager checks the URL, the user sees what it found and the warnings, then
    names it. An unreachable URL shows the error and adds nothing"""
    open_panel(webui, "Devices")
    visible_button(webui, "Add Device").click()
    modal = webui.locator("#add-device-modal")

    modal.locator(".pyri-add-device-url").click()
    answer_prompt(webui, "rr+tcp://localhost:1?service=raw_counter")
    alert = webui.locator(".pyri-dialog-alert")
    expect(alert).to_be_visible(timeout=30000)
    expect(alert).to_contain_text("Could not connect")
    alert.locator(".pyri-dialog-ok").click()
    expect(alert).to_have_count(0)
    assert not any(d.service_name == util.RAW_SERVICE_NAME for d in pyri_core.getf_active_devices())

    modal.locator(".pyri-add-device-url").click()
    answer_prompt(webui, util.RAW_SERVICE_URL)
    confirm = webui.locator(".pyri-dialog-confirm")
    expect(confirm).to_be_visible(timeout=30000)
    expect(confirm).to_contain_text("Raw service")
    expect(confirm).to_contain_text(util.RAW_SERVICE_TYPE)
    expect(confirm).to_contain_text("no nodeid or nodename")
    confirm.locator(".pyri-dialog-ok").click()
    answer_prompt(webui, "it_web_url")
    try:
        util.wait_for(
            lambda: "it_web_url" in _active_nicknames(pyri_core), timeout=30, message="the service was not added"
        )
        assert list(pyri_core.getf_device_info("it_web_url").urls) == [util.RAW_SERVICE_URL]
    finally:
        pyri_core.remove_device("it_web_url")


def test_pyri_procedure(webui):
    """Create a PyRI procedure in the editor, save it and run it, and see its output in the Output panel"""
    open_panel(webui, "Procedures")
    visible_button(webui, "New PyRI").click()
    # The dialog is in the page and does not block JavaScript, so the connections to the services stay up while the
    # user types (window.prompt blocked them)
    answer_prompt(webui, "webui_pyri_test", delay_ms=5000)
    frame = editor_frame(webui, "/pyri_editor.html")
    frame.wait_for_function("editorReady()", timeout=60000)
    # The editor loads the stored procedure once it is ready; wait for it, or it replaces the source set here
    frame.wait_for_function("getValue().includes('def webui_pyri_test')", timeout=60000)
    frame.evaluate("src => setValue(src)", 'def webui_pyri_test():\n    print("hello from " + "the PyRI editor")\n')
    visible_button(webui, "Save").click()
    webui.wait_for_timeout(1000)
    visible_button(webui, "Run").click()
    open_panel(webui, "Output")
    expect(webui.get_by_text("hello from the PyRI editor").first).to_be_visible(timeout=60000)


def test_blockly_procedure(webui):
    """Create a Blockly procedure in the Blockly editor (Blockly 13 in the browser), save and run it: the sandbox
    compiles it with QuickJS"""
    open_panel(webui, "Procedures")
    visible_button(webui, "New Blockly").click()
    answer_prompt(webui, "webui_blockly_test")
    frame = editor_frame(webui, "/pyri_blockly_workspace.html")
    frame.wait_for_function("blocklyReady()", timeout=60000)
    # The editor loads the stored procedure once Blockly is ready; wait for it, or it replaces the blocks set here
    frame.wait_for_function("getBlocklyJsonText().includes('procedures_defnoreturn')", timeout=60000)
    procedure = {
        "blocks": {
            "languageVersion": 0,
            "blocks": [
                {
                    "type": "procedures_defnoreturn",
                    "id": "proc",
                    "x": 20,
                    "y": 20,
                    "fields": {"NAME": "webui_blockly_test"},
                    "inputs": {
                        "STACK": {
                            "block": {
                                "type": "text_print",
                                "id": "print",
                                "inputs": {
                                    "TEXT": {
                                        "shadow": {
                                            "type": "text",
                                            "id": "text",
                                            "fields": {"TEXT": "hello from the Blockly editor"},
                                        }
                                    }
                                },
                            }
                        }
                    },
                }
            ],
        }
    }
    frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(procedure))
    # The block is in the workspace, rendered by Blockly
    expect(frame.locator(".blocklyText", has_text="hello from the Blockly editor").first).to_be_visible()
    visible_button(webui, "Save").click()
    webui.wait_for_timeout(1000)
    visible_button(webui, "Run").click()
    open_panel(webui, "Output")
    expect(webui.get_by_text("hello from the Blockly editor").first).to_be_visible(timeout=60000)


def _blockly_print_procedure(name, value_blocks):
    """Blockly JSON for a procedure that prints each value block"""
    stack = None
    for i, v in reversed(list(enumerate(value_blocks))):
        b = {"type": "text_print", "id": f"print{i}", "inputs": {"TEXT": {"block": v}}}
        if stack is not None:
            b["next"] = {"block": stack}
        stack = b
    proc = {
        "type": "procedures_defnoreturn",
        "id": "proc",
        "x": 20,
        "y": 20,
        "fields": {"NAME": name},
        "inputs": {"STACK": {"block": stack}},
    }
    return {"blocks": {"languageVersion": 0, "blocks": [proc]}}


def test_blockly_linalg_geometry_blocks(webui, pyri_logs):
    """The Linalg and Geometry toolbox flyouts render, and a procedure with the robotics linalg and geometry blocks
    runs"""

    def num(n):
        return {"block": {"type": "math_number", "fields": {"NUM": n}}}

    def vec(text):
        return {"block": {"type": "linalg_vector", "fields": {"VECTOR": text}}}

    pose = {
        "block": {
            "type": "geometry_pose_new",
            "inputs": {k: num(v) for k, v in zip(["X", "Y", "Z", "R_X", "R_P", "R_Y"], [3, 4, 0, 0, 0, 0])},
        }
    }
    origin = {
        "block": {"type": "geometry_pose_new", "inputs": {k: num(0) for k in ["X", "Y", "Z", "R_X", "R_P", "R_Y"]}}
    }
    open_panel(webui, "Procedures")
    visible_button(webui, "New Blockly").click()
    answer_prompt(webui, "webui_linalg_test")
    # Other tests leave Blockly editors open: find this procedure's editor
    frame = editor_frame_with(
        webui, "/pyri_blockly_workspace.html", "blocklyReady()", "getBlocklyJsonText().includes('webui_linalg_test')"
    )

    for category in ["Linalg", "Geometry"]:
        row = frame.locator(".blocklyToolboxCategory", has_text=re.compile(f"^\\s*{category}\\s*$")).first
        row.click()
        flyout_blocks = frame.locator(".blocklyFlyout:visible .blocklyDraggable")
        expect(flyout_blocks.first).to_be_visible(timeout=30000)
        assert flyout_blocks.count() > 10
        webui.screenshot(path=pyri_logs / f"blockly_{category.lower()}_flyout.png")
        row.click()

    procedure = _blockly_print_procedure(
        "webui_linalg_test",
        [
            {"type": "linalg_unary_op", "fields": {"OP": "NORM"}, "inputs": {"INPUT": vec("3,4")}},
            {"type": "linalg_unary_op", "fields": {"OP": "MAX"}, "inputs": {"INPUT": vec("3,7")}},
            {"type": "linalg_is_close", "inputs": {"A": vec("1,2"), "B": vec("1,2.0001"), "TOLERANCE": num(0.001)}},
            {"type": "geometry_pose_difference", "fields": {"OP": "DISTANCE"}, "inputs": {"A": pose, "B": origin}},
        ],
    )
    frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(procedure))
    expect(frame.locator(".blocklyText:visible", has_text="between poses").first).to_be_visible()
    webui.screenshot(path=pyri_logs / "blockly_linalg_procedure.png")
    visible_button(webui, "Save").click()
    webui.wait_for_timeout(1000)
    visible_button(webui, "Run").click()
    open_panel(webui, "Output")
    for text in ["5.0", "7.0", "True"]:
        expect(webui.get_by_text(text, exact=True).first).to_be_visible(timeout=60000)


def test_jog_robot(webui, sim_devices, mini_sim):
    """Jog joint 1 of the simulator robot from the Jogging panel"""
    open_panel(webui, "Jogging")
    robot_select = webui.locator("select:visible").first
    expect(robot_select.locator("option", has_text="robot")).to_have_count(1, timeout=60000)
    robot_select.select_option("robot")
    visible_button(webui, "Enable Jog").click()
    webui.wait_for_timeout(1000)

    def joint_1():
        return float(np.rad2deg(mini_sim.robot_state.PeekInValue()[0].joint_position[0]))

    before = joint_1()
    visible_button(webui, "J1+").hover()
    webui.mouse.down()
    webui.wait_for_timeout(2000)
    webui.mouse.up()
    util.wait_for(
        lambda: joint_1() > before + 1.0,
        timeout=15,
        message=f"joint 1 did not move (was {before:.2f} degrees, now {joint_1():.2f})",
    )


def test_jog_panel_position(webui, sim_devices, mini_sim):
    """The Jogging panel shows the robot's current joint angles and tool position, and updates them as it moves"""
    open_panel(webui, "Jogging")
    robot_select = webui.locator("select:visible").first
    expect(robot_select.locator("option", has_text="robot")).to_have_count(1, timeout=60000)
    robot_select.select_option("robot")
    visible_button(webui, "Enable Jog").click()

    def sim_joint_1():
        return float(np.rad2deg(mini_sim.robot_state.PeekInValue()[0].joint_position[0]))

    def shown_joint_1():
        try:
            return float(webui.locator("#joint_pos_0").first.text_content())
        except ValueError:
            return None

    def shown_tcp():
        return webui.locator("td", has_text=re.compile(r"^\s*\[")).nth(1).text_content().strip()

    util.wait_for(
        lambda: shown_joint_1() is not None and abs(shown_joint_1() - sim_joint_1()) < 0.5,
        timeout=30,
        message=f"The panel shows joint 1 at {shown_joint_1()}, the robot is at {sim_joint_1():.2f}",
    )
    tcp_before = shown_tcp()
    visible_button(webui, "J1+").hover()
    webui.mouse.down()
    webui.wait_for_timeout(2000)
    webui.mouse.up()
    webui.wait_for_timeout(1000)
    util.wait_for(
        lambda: abs(shown_joint_1() - sim_joint_1()) < 0.5,
        timeout=15,
        message=f"The panel shows joint 1 at {shown_joint_1()}, the robot is at {sim_joint_1():.2f}",
    )
    assert shown_tcp() != tcp_before, f"The tool position shown did not change: {tcp_before}"


def test_jog_joint_pose_save_and_load(webui, sim_devices, variable_storage):
    """The Jogging panel's standby editor is in degrees, and saves and loads joint poses in radians"""
    open_panel(webui, "Jogging")
    robot_select = webui.locator("select:visible").first
    expect(robot_select.locator("option", has_text="robot")).to_have_count(1, timeout=60000)
    robot_select.select_option("robot")
    visible_button(webui, "Edit Standby").click()
    editor = webui.locator("#joint_jog_standby_edit")
    expect(editor.locator("#standby_j5_angle_in")).to_be_visible(timeout=30000)

    def value(name):
        try:
            return list(variable_storage.getf_variable_value("globals", name).data)
        except Exception:
            return None

    degrees = [10.0, -80.0, 80.0, -90.0, -80.0, 15.0]
    for i, d in enumerate(degrees):
        editor.locator(f"#standby_j{i}_angle_in").fill(str(d))
    visible_button(webui, "Save Standby Joint Pose").click()
    answer_picker(webui, "jog_saved_pose", listed=False)
    try:
        saved = util.wait_for(lambda: value("jog_saved_pose"), timeout=30, message="the joint pose was not saved")
        np.testing.assert_allclose(saved, np.deg2rad(degrees))
    finally:
        variable_storage.delete_variable("globals", "jog_saved_pose")

    loaded = [20.0, -70.0, 70.0, -100.0, -90.0, 5.0]
    util.add_global(variable_storage, "jog_loaded_pose", "double[]", np.deg2rad(loaded), tags=["kind:joint_pose"])
    try:
        visible_button(webui, "Refresh").click()
        pose_select = editor.locator("select")
        expect(pose_select.locator("option", has_text="jog_loaded_pose")).to_have_count(1, timeout=30000)
        pose_select.select_option("jog_loaded_pose")
        visible_button(webui, "Load Joint Pose").click()
        for i, d in enumerate(loaded):
            expect(editor.locator(f"#standby_j{i}_angle_in")).to_have_value(f"{d:.4f}", timeout=30000)
    finally:
        variable_storage.delete_variable("globals", "jog_loaded_pose")
        visible_button(webui, "Cancel").click()
        expect(editor).to_be_hidden()


def test_jog_robot_touch(webui, sim_devices, mini_sim):
    """Jog joint 1 by holding J1- on a touchscreen: the robot moves while the button is held and stops when it is
    released, and a long press does not open the context menu"""
    open_panel(webui, "Jogging")
    robot_select = webui.locator("select:visible").first
    expect(robot_select.locator("option", has_text="robot")).to_have_count(1, timeout=60000)
    robot_select.select_option("robot")
    visible_button(webui, "Enable Jog").click()
    webui.wait_for_timeout(1000)

    def joint_1():
        return float(np.rad2deg(mini_sim.robot_state.PeekInValue()[0].joint_position[0]))

    # Whether each contextmenu event was cancelled, seen after the page's handlers ran
    webui.evaluate("""() => {
        window.pyriTestContextMenus = [];
        window.addEventListener("contextmenu", e => window.pyriTestContextMenus.push(e.defaultPrevented));
    }""")
    cdp = webui.context.new_cdp_session(webui)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
    try:
        box = visible_button(webui, "J1-").bounding_box()
        point = {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2, "id": 1}
        before = joint_1()
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        # The robot moves while the button is held, before it is released
        util.wait_for(
            lambda: joint_1() < before - 1.0,
            timeout=15,
            message=f"joint 1 did not move while the button was held (was {before:.2f} degrees, now {joint_1():.2f})",
        )
        webui.wait_for_timeout(1500)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    finally:
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": False})
        cdp.detach()
    # It stops when released
    webui.wait_for_timeout(1000)
    stopped = joint_1()
    webui.wait_for_timeout(1000)
    assert abs(joint_1() - stopped) < 0.2, f"joint 1 kept moving after release ({stopped:.2f} -> {joint_1():.2f})"
    # A long press may fire contextmenu: the jog button cancels it, so no menu opens
    context_menus = webui.evaluate("window.pyriTestContextMenus")
    assert all(context_menus), f"A context menu was not cancelled: {context_menus}"


def exact_cell(webui, text):
    # A table cell, or in a narrow window, where bootstrap-table shows each row as a card, a card's value
    return webui.locator(":is(td, .card-view-value):visible", has_text=re.compile(f"^\\s*{re.escape(text)}\\s*$"))


def test_lists_follow_changes(webui, variable_storage):
    """The Procedures and Globals lists show procedures and globals added and deleted elsewhere (another WebUI, the
    VS Code extension, a script), without Refresh Table: they follow the variable storage's changes"""

    def cell(text):
        return exact_cell(webui, text)

    open_panel(webui, "Procedures")
    util.add_procedure(variable_storage, "made_elsewhere", "def made_elsewhere():\n    pass\n", "pyri")
    expect(cell("made_elsewhere")).to_have_count(1, timeout=30000)
    variable_storage.delete_variable("procedure", "made_elsewhere")
    expect(cell("made_elsewhere")).to_have_count(0, timeout=30000)

    open_panel(webui, "Globals")
    util.add_global(variable_storage, "global_made_elsewhere", "string", "x")
    expect(cell("global_made_elsewhere")).to_have_count(1, timeout=30000)
    variable_storage.delete_variable("globals", "global_made_elsewhere")
    expect(cell("global_made_elsewhere")).to_have_count(0, timeout=30000)


def test_procedure_copy_runs(webui, variable_storage, sandbox):
    """Copy Procedure in the Procedures list: the copy's function is renamed with it, so the copy runs (the sandbox
    runs the function named after the procedure)"""
    name, copy = "webui_copy_source", "webui_copy_test"
    util.add_procedure(variable_storage, name, f"def {name}():\n    print('copied in the WebUI')\n", "pyri")
    try:
        open_panel(webui, "Procedures")
        row = webui.locator("tr:visible", has=exact_cell(webui, name))
        expect(row).to_have_count(1, timeout=30000)
        row.locator(".procedure_list_copy").click()
        answer_prompt(webui, copy)
        expect(exact_cell(webui, copy)).to_have_count(1, timeout=30000)
        assert variable_storage.getf_variable_value("procedure", copy).data.startswith(f"def {copy}():")
        assert "copied in the WebUI" in "\n".join(util.run_procedure(sandbox, copy).printed)
    finally:
        for n in (name, copy):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass


def test_webui_server_lists_from_sandbox(webui_url, variable_storage):
    """The WebUI server gets the Blockly toolbox, blocks and functions from the sandbox, so they include the user
    modules and the procedure call blocks"""
    import json as _json
    import urllib.request

    util.add_user_module(
        variable_storage,
        "um_webui",
        "from pyri.user_module import sandbox_function, procedure\n"
        "@sandbox_function\ndef um_webui_fn(x):\n    return x\n"
        "@procedure\ndef hello(n: int):\n    pass\n",
    )
    try:

        def get(path):
            with urllib.request.urlopen(webui_url + path, timeout=30) as f:
                return _json.loads(f.read())

        functions = {f["name"] for f in get("sandbox_functions/all_functions.json")["all_functions"]}
        assert "um_webui_fn" in functions
        blocks = {b["name"] for b in get("blockly_blocks/pyri_blocks.json")}
        assert "procedure_call_um_webui__hello" in blocks
        toolbox = get("blockly_blocks/toolbox.json")
        assert "Procedures" in [c.get("name") for c in toolbox["contents"]]
        procedures = {p["name"] for p in get("sandbox_functions/procedures.json")}
        assert "um_webui.hello" in procedures
    finally:
        variable_storage.delete_variable("user_module", "um_webui")


def test_module_procedures_listed_and_run(webui, variable_storage):
    """User module procedures show in the Procedures list (run only: they're edited in VS Code), follow module
    changes, and run from the list"""
    src = (
        "from pyri.user_module import procedure\n"
        "@procedure\n"
        "def wave():\n"
        "    '''Wave from a user module'''\n"
        "    print('waved from a module')\n"
    )
    util.add_user_module(variable_storage, "um_list", src)
    try:
        open_panel(webui, "Procedures")
        row = webui.locator("tr:visible", has=exact_cell(webui, "um_list.wave"))
        expect(row).to_have_count(1, timeout=30000)
        expect(row).to_contain_text("User module")
        expect(row.locator(".procedure_list_open")).to_have_count(0)
        row.locator(".procedure_list_play").click()
        open_panel(webui, "Output")
        expect(webui.get_by_text("waved from a module").first).to_be_visible(timeout=30000)
        open_panel(webui, "Procedures")
    finally:
        variable_storage.delete_variable("user_module", "um_list")
    expect(exact_cell(webui, "um_list.wave")).to_have_count(0, timeout=30000)


def test_program_step_module_procedure(webui, variable_storage):
    """The step editor's procedure picker lists user module procedures, and a step with one saves without the
    invalid name or missing procedure warnings"""
    util.add_user_module(
        variable_storage,
        "um_step",
        "from pyri.user_module import procedure\n@procedure\ndef go():\n    pass\n",
    )
    modal = webui.locator("#program_main_edit_step_modal")
    step_name = None
    try:
        open_panel(webui, "Main")
        visible_button(webui, "Add Step").click()
        expect(modal).to_be_visible(timeout=30000)
        step_name = modal.locator("#program_main_edit_step_name").input_value()
        modal.locator(".program_main_select_procedure").click()
        answer_picker(webui, "um_step.go")
        expect(modal.locator("#program_main_edit_step_procedure")).to_have_value("um_step.go")
        modal.locator("footer button", has_text="OK").click()
        expect(modal).to_be_hidden(timeout=30000)
        card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
        expect(card).to_contain_text("um_step.go")
    finally:
        if modal.is_visible():
            modal.locator("footer button", has_text="Cancel").click()
            expect(modal).to_be_hidden()
        if step_name:
            card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
            if card.count():
                card.locator(".delete_step").click()
                expect(card).to_have_count(0)
        variable_storage.delete_variable("user_module", "um_step")


def test_globals_bundles_and_show_quiet(webui, variable_storage, pyri_logs):
    """The Globals list shows a bundle as a row that expands to its members; quiet globals show only in an expanded
    bundle, or with Show quiet"""

    def cell(text):
        return exact_cell(webui, text)

    util.add_global(variable_storage, "web_bundle_a", "string", "a", tags=["bundle:web_bundle=1", "display:quiet"])
    util.add_global(variable_storage, "web_bundle_b", "string", "b", tags=["bundle:web_bundle=2"])
    try:
        open_panel(webui, "Globals")
        expect(cell("web_bundle")).to_have_count(1, timeout=30000)
        expect(cell("web_bundle_b")).to_have_count(1)
        expect(cell("web_bundle_a")).to_have_count(0)

        bundle_row = webui.locator("tr:visible", has=cell("web_bundle"))
        toggle = bundle_row.locator(".pyri_bundle_toggle")
        toggle.click()
        expect(cell("web_bundle_a")).to_have_count(1, timeout=10000)
        expect(cell("web_bundle_b")).to_have_count(2)
        # The bundle's color is a stripe on the left of the row's first cell only, not a line at every column
        expect(bundle_row).to_have_class(re.compile(r"\bpyri-bundle-row\b"))
        stripes = bundle_row.locator("td").evaluate_all(
            "cells => cells.map(c => getComputedStyle(c).boxShadow !== 'none' || c.style.borderLeft !== '')"
        )
        assert stripes[0] and not any(stripes[1:]), stripes
        webui.screenshot(path=pyri_logs / "globals_bundle_rows.png")
        # The same in table view (the table's toggle button switches between the views)
        webui.locator("button[name=toggle]:visible").first.click()
        expect(bundle_row.locator("td")).not_to_have_count(1)
        stripes = bundle_row.locator("td").evaluate_all(
            "cells => cells.map(c => getComputedStyle(c).boxShadow !== 'none' || c.style.borderLeft !== '')"
        )
        assert stripes[0] and not any(stripes[1:]), stripes
        webui.screenshot(path=pyri_logs / "globals_bundle_rows_table.png")
        webui.locator("button[name=toggle]:visible").first.click()
        toggle.click()
        expect(cell("web_bundle_a")).to_have_count(0, timeout=10000)
        # The ▸ in the Bundle column toggles too (▾ when shown)
        bundle_row.locator(".pyri-bundle-twistie", has_text="▸").click()
        expect(cell("web_bundle_a")).to_have_count(1, timeout=10000)
        bundle_row.locator(".pyri-bundle-twistie", has_text="▾").click()
        expect(cell("web_bundle_a")).to_have_count(0, timeout=10000)

        show_quiet = webui.locator(".pyri-show-quiet:visible")
        show_quiet.click()
        expect(cell("web_bundle_a")).to_have_count(1, timeout=10000)
        show_quiet.click()
        expect(cell("web_bundle_a")).to_have_count(0, timeout=10000)
    finally:
        variable_storage.delete_bundle("globals", "web_bundle", True)
    expect(cell("web_bundle")).to_have_count(0, timeout=30000)
    expect(cell("web_bundle_b")).to_have_count(0, timeout=30000)


def test_configuration_selector(webui, sim_devices, variable_storage):
    """The Devices panel's configuration selector switches the active devices; the Globals list shows which
    globals are per-configuration"""
    variable_storage.add_configuration("it_web", "integration test")
    util.add_global(variable_storage, "web_config_global", "string", "x")
    variable_storage.setf_variable_per_configuration("globals", "web_config_global", True)
    try:
        open_panel(webui, "Devices")
        dropdown = webui.locator(".pyri-configuration:visible").first
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: default", timeout=30000)
        expect(exact_cell(webui, "robot")).to_have_count(1, timeout=30000)
        dropdown.locator(".dropdown-toggle").click()
        dropdown.locator(".dropdown-item", has_text="it_web").click()
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: it_web", timeout=30000)
        expect(exact_cell(webui, "robot")).to_have_count(0, timeout=30000)
        assert variable_storage.getf_current_configuration() == "it_web"

        open_panel(webui, "Globals")
        expect(exact_cell(webui, "per configuration (it_web)")).to_have_count(1, timeout=30000)

        open_panel(webui, "Devices")
        dropdown.locator(".dropdown-toggle").click()
        dropdown.locator(".dropdown-item", has_text="default").click()
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: default", timeout=30000)
        expect(exact_cell(webui, "robot")).to_have_count(1, timeout=30000)
    finally:
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_variable("globals", "web_config_global")
        variable_storage.delete_configuration("it_web")


def test_configuration_dropdowns_follow_add_and_delete(webui, sim_devices, variable_storage):
    """A configuration added or deleted with a panel's dropdown shows in both panels' dropdowns, without reloading"""

    def items(panel):
        open_panel(webui, panel)
        return webui.locator(".pyri-configuration:visible").first

    def open_menu(dropdown):
        dropdown.locator(".dropdown-toggle").click()
        expect(dropdown.locator(".dropdown-menu")).to_be_visible()

    def form_ok():
        dialog = webui.locator(".pyri-dialog-form")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0)

    try:
        dropdown = items("Devices")
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: default", timeout=30000)
        open_menu(dropdown)
        dropdown.locator(".pyri-configuration-add .dropdown-item").click()
        dialog = webui.locator(".pyri-dialog-form")
        expect(dialog).to_be_visible(timeout=30000)
        dialog.locator(".pyri-dialog-field-name input").fill("it_dropdown")
        form_ok()  # It becomes the current configuration (the default)
        expect(dropdown.locator(".dropdown-item", has_text="it_dropdown")).to_have_count(1, timeout=30000)
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: it_dropdown", timeout=30000)
        assert variable_storage.getf_current_configuration() == "it_dropdown"
        webui.keyboard.press("Escape")

        dropdown = items("Globals")
        expect(dropdown.locator(".dropdown-item", has_text="it_dropdown")).to_have_count(1, timeout=30000)
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: it_dropdown", timeout=30000)
        open_menu(dropdown)
        dropdown.locator(".dropdown-item", has_text="default").click()
        expect(dropdown.locator(".dropdown-toggle")).to_contain_text("Configuration: default", timeout=30000)
        open_menu(dropdown)
        dropdown.locator(".pyri-configuration-delete .dropdown-item").click()
        dialog = webui.locator(".pyri-dialog-form")
        expect(dialog).to_be_visible(timeout=30000)
        dialog.locator(".pyri-dialog-field-name select").select_option("it_dropdown")
        form_ok()
        expect(dropdown.locator(".dropdown-item", has_text="it_dropdown")).to_have_count(0, timeout=30000)
        assert "it_dropdown" not in [c.name for c in variable_storage.getf_configurations()]

        dropdown = items("Devices")
        expect(dropdown.locator(".dropdown-item", has_text="it_dropdown")).to_have_count(0, timeout=30000)
    finally:
        if "it_dropdown" in [c.name for c in variable_storage.getf_configurations()]:
            variable_storage.setf_current_configuration("default")
            variable_storage.delete_configuration("it_dropdown")


def _form(webui):
    dialog = webui.locator(".pyri-dialog-form")
    expect(dialog).to_be_visible(timeout=30000)
    return dialog


def _new_global(webui, type_label, name):
    """Globals → New Variable, choose the type and name: the type's dialog opens"""
    open_panel(webui, "Globals")
    visible_button(webui, "New Variable").click()
    modal = webui.locator("#new_variable_modal")
    expect(modal).to_be_visible(timeout=30000)
    modal.locator("#new-variable-type-select").select_option(label=type_label)
    modal.locator("#new-variable-name-input").fill(name)
    modal.locator("button", has_text="Create").click()
    expect(modal).to_be_hidden(timeout=30000)
    return _form(webui)


def _edit_global(webui, name):
    open_panel(webui, "Globals")
    row = webui.locator("tr:visible", has=exact_cell(webui, name))
    expect(row).to_have_count(1, timeout=30000)
    row.locator(".globals_table_open").click()


def _wait_for_value(webui, read, expected, timeout_ms=30000):
    """Wait for the stored value: a dialog closes before its value is saved"""
    for _ in range(timeout_ms // 200):
        value = read()
        if np.array_equal(np.asarray(value), np.asarray(expected)):
            return value
        webui.wait_for_timeout(200)
    assert False, f"{value!r} != {expected!r}"


def test_globals_new_simple_variables(webui, variable_storage, pyri_logs):
    """New Variable creates the simple types (Number, Integer, Boolean, String, Number Array and Matrix) from their
    dialogs; invalid input shows the form again with the text kept and why"""
    cases = [
        ("Number", "web_new_number", "2.5", "double", np.array([2.5])),
        ("Integer", "web_new_integer", "-7", "int32", np.array([-7], dtype=np.int32)),
        ("Boolean", "web_new_bool", True, "bool", np.array([True])),
        ("String", "web_new_string", "line 1\nline 2", "string", "line 1\nline 2"),
        ("Number Array", "web_new_array", "1, 2.5 3", "double[]", np.array([1.0, 2.5, 3.0])),
        ("Matrix", "web_new_matrix", "1 2\n3 4", "double[*]", np.array([[1.0, 2.0], [3.0, 4.0]])),
    ]
    try:
        for label, name, entered, datatype, expected in cases:
            dialog = _new_global(webui, label, name)
            value = dialog.locator(".pyri-dialog-field-value .pyri-dialog-input")
            if isinstance(entered, bool):
                value.set_checked(entered)
            else:
                value.fill(entered)
            dialog.locator(".pyri-dialog-field-doc input").fill(f"{label} doc")
            if label == "Matrix":
                webui.screenshot(path=pyri_logs / "globals_new_matrix.png")
            dialog.locator(".pyri-dialog-ok").click()
            expect(dialog).to_have_count(0, timeout=30000)
            expect(exact_cell(webui, name)).to_have_count(1, timeout=30000)
            info = variable_storage.getf_variable_info("globals", name)
            assert info.datatype == datatype
            assert info.doc == f"{label} doc"
            data = variable_storage.getf_variable_value("globals", name).data
            if isinstance(expected, str):
                assert data == expected
            else:
                assert data.dtype == expected.dtype
                np.testing.assert_array_equal(data, expected)

        # A ragged matrix: the form shows again, with the error and the text kept
        dialog = _new_global(webui, "Matrix", "web_new_bad")
        value = dialog.locator(".pyri-dialog-field-value textarea")
        value.fill("1 2\n3")
        dialog.locator(".pyri-dialog-ok").click()
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-error")).to_contain_text("same number of values", timeout=30000)
        expect(dialog.locator(".pyri-dialog-field-value textarea")).to_have_value("1 2\n3")
        webui.screenshot(path=pyri_logs / "globals_new_error.png")
        dialog.locator(".pyri-dialog-cancel").click()
        expect(dialog).to_have_count(0)
        assert len(variable_storage.filter_variables("globals", "web_new_bad", [])) == 0
    finally:
        for _, name, *_ in cases:
            try:
                variable_storage.delete_variable("globals", name)
            except Exception:
                pass


def test_globals_edit_simple_variables(webui, variable_storage, pyri_logs):
    """The Globals list's edit button opens the editor of the variable's type: the simple types, also those New
    Variable doesn't offer (int16[]), and a per-configuration variable's value for the current configuration. A type
    with no editor says so"""
    util.add_global(variable_storage, "web_edit_string", "string", "old")
    util.add_global(variable_storage, "web_edit_int16s", "int16[]", np.array([1, 2], dtype=np.int16))
    util.add_global(variable_storage, "web_edit_config", "double", np.array([1.0]))
    variable_storage.setf_variable_per_configuration("globals", "web_edit_config", True)
    util.add_global(variable_storage, "web_edit_map", "double{string}", {"a": 1.0})
    try:
        _edit_global(webui, "web_edit_string")
        dialog = _form(webui)
        value = dialog.locator(".pyri-dialog-field-value textarea")
        expect(value).to_have_value("old")
        value.fill("new\ntext")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        _wait_for_value(
            webui, lambda: variable_storage.getf_variable_value("globals", "web_edit_string").data, "new\ntext"
        )

        _edit_global(webui, "web_edit_int16s")
        dialog = _form(webui)
        value = dialog.locator(".pyri-dialog-field-value .pyri-dialog-input")
        expect(value).to_have_value("1, 2")
        value.fill("3, 40000")  # Out of range for int16
        dialog.locator(".pyri-dialog-ok").click()
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-error")).to_contain_text("out of range", timeout=30000)
        dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").fill("3, -4")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        data = _wait_for_value(
            webui, lambda: variable_storage.getf_variable_value("globals", "web_edit_int16s").data, [3, -4]
        )
        assert data.dtype == np.int16

        _edit_global(webui, "web_edit_config")
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-message")).to_contain_text("configuration: default")
        dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").fill("4.25")
        webui.screenshot(path=pyri_logs / "globals_edit_per_configuration.png")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        _wait_for_value(
            webui,
            lambda: (
                variable_storage.getf_variable_value_for_configuration("globals", "web_edit_config", "default").data
            ),
            [4.25],
        )

        _edit_global(webui, "web_edit_map")
        alert = webui.locator(".pyri-dialog-alert")
        expect(alert).to_contain_text("There is no editor", timeout=30000)
        alert.locator(".pyri-dialog-ok").click()
        expect(alert).to_have_count(0)
    finally:
        for name in ("web_edit_string", "web_edit_int16s", "web_edit_config", "web_edit_map"):
            try:
                variable_storage.delete_variable("globals", name)
            except Exception:
                pass


def test_globals_joint_pose_dialogs(webui, sim_devices, variable_storage, pyri_logs):
    """New Variable's Joint Pose and the edit button of a joint pose: in degrees, stored in radians; a pose can come
    from the robot's current position; saving an unchanged pose keeps it exactly"""

    def value(name):
        return variable_storage.getf_variable_value("globals", name).data

    # The robot's state is known once the Jogging panel lists it
    open_panel(webui, "Jogging")
    expect(webui.locator("select:visible").first.locator("option", has_text="robot")).to_have_count(1, timeout=60000)

    original = np.array([0.1234567890123, -1.0, 1.5, -0.5, 0.25, 3.0])
    util.add_global(variable_storage, "web_jp_edit", "double[]", original, tags=["kind:joint_pose"])
    try:
        # New: from the robot's current position, which the angles field starts with. The dialog offers it once the
        # browser has the robot's state: after earlier tests add the robot again, the Jogging panel lists it sooner
        for _ in range(30):
            dialog = _new_global(webui, "Joint Pose", "web_jp_robot")
            if dialog.locator(".pyri-dialog-field-source select").count():
                break
            dialog.locator(".pyri-dialog-cancel").click()
            expect(dialog).to_have_count(0)
            webui.wait_for_timeout(1000)
        else:
            # Tells whether the devices states service has the robot's state, or only the browser lacks it
            st = util.connect(util.DEVICES_STATES_URL).devices_states.PeekInValue()[0].devices_states.get("robot")
            server = None if st is None else (st.connected, st.ready, [e.type for e in (st.state or [])])
            assert False, (
                "The New Joint Pose dialog never offered the robot's current position. devices_states has robot "
                f"(connected, ready, state types): {server}"
            )
        prefilled = dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").input_value()
        robot_deg = [float(x) for x in prefilled.split(",")]
        assert len(robot_deg) == 6, prefilled
        dialog.locator(".pyri-dialog-field-source select").select_option("robot:robot")
        webui.screenshot(path=pyri_logs / "globals_new_joint_pose.png")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        expect(exact_cell(webui, "web_jp_robot")).to_have_count(1, timeout=30000)
        info = variable_storage.getf_variable_info("globals", "web_jp_robot")
        assert info.datatype == "double[]" and "kind:joint_pose" in list(info.tags)
        np.testing.assert_allclose(value("web_jp_robot"), np.deg2rad(robot_deg), atol=1e-3)

        # New: typed in degrees, after an invalid entry
        dialog = _new_global(webui, "Joint Pose", "web_jp_typed")
        dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").fill("10, x")
        dialog.locator(".pyri-dialog-ok").click()
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-error")).to_contain_text("isn't a number", timeout=30000)
        dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").fill("10, -80, 80, -90, -80, 15")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        expect(exact_cell(webui, "web_jp_typed")).to_have_count(1, timeout=30000)
        np.testing.assert_allclose(value("web_jp_typed"), np.deg2rad([10, -80, 80, -90, -80, 15]))

        # Edit: shown in degrees; saved unchanged, the radians are kept exactly
        _edit_global(webui, "web_jp_edit")
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-message")).to_contain_text("Edit Joint Pose")
        field = dialog.locator(".pyri-dialog-field-value .pyri-dialog-input")
        expect(field).to_have_value("7.073553, -57.29578, 85.943669, -28.64789, 14.323945, 171.887339")
        webui.screenshot(path=pyri_logs / "globals_edit_joint_pose.png")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        webui.wait_for_timeout(1000)
        np.testing.assert_array_equal(value("web_jp_edit"), original)

        _edit_global(webui, "web_jp_edit")
        dialog = _form(webui)
        dialog.locator(".pyri-dialog-field-value .pyri-dialog-input").fill("1 2 3 4 5 6")
        dialog.locator(".pyri-dialog-ok").click()
        expect(dialog).to_have_count(0, timeout=30000)
        _wait_for_value(webui, lambda: np.round(value("web_jp_edit"), 12), np.round(np.deg2rad([1, 2, 3, 4, 5, 6]), 12))
    finally:
        for name in ("web_jp_edit", "web_jp_robot", "web_jp_typed"):
            try:
                variable_storage.delete_variable("globals", name)
            except Exception:
                pass


def test_camera_list_follows_devices(webui, sim_devices):
    """The Cameras list shows cameras added and removed in the device manager, without Refresh Table"""
    device_manager = sim_devices
    camera = next(
        d.device for d in device_manager.getf_detected_devices() if str(d.device.name) == util.SIM_DEVICES["camera"]
    )
    open_panel(webui, "Cameras")
    cell = exact_cell(webui, "camera_added_elsewhere")
    device_manager.add_device(camera, "camera_added_elsewhere", [])
    try:
        expect(cell).to_have_count(1, timeout=60000)
    finally:
        device_manager.remove_device("camera_added_elsewhere")
    expect(cell).to_have_count(0, timeout=60000)


def test_camera_view(webui, sim_devices, pyri_logs):
    """Open the simulator camera in the Cameras panel and see an image"""
    open_panel(webui, "Cameras")
    visible_button(webui, "Refresh Table").click()
    row = webui.locator("tr:visible", has_text="camera").filter(has=webui.locator(".camera_list_open")).first
    expect(row).to_be_visible(timeout=60000)
    row.locator(".camera_list_open").click()
    # The frames are drawn with PixiJS in a canvas (pyri_image_view.js)
    view = webui.locator(".pyri-image-view:visible").first
    expect(view.locator("canvas")).to_be_visible(timeout=60000)
    # Several new frames, at the camera's resolution
    webui.wait_for_function(
        "el => el.pyriImageView && el.pyriImageView.frames >= 5 && el.pyriImageView.imageWidth > 100",
        arg=view.element_handle(),
        timeout=60000,
    )
    # The frame rate the viewer shows, for the logs
    frames_before = view.evaluate("el => el.pyriImageView.frames")
    webui.wait_for_timeout(5000)
    fps = (view.evaluate("el => el.pyriImageView.frames") - frames_before) / 5
    size = view.evaluate("el => [el.pyriImageView.imageWidth, el.pyriImageView.imageHeight]")
    (pyri_logs / "camera_view.txt").write_text(f"{fps:.1f} frames/s shown, image {size[0]}x{size[1]}\n")
    webui.screenshot(path=pyri_logs / "camera_view.png")


def test_program_step_procedure_picker(webui, variable_storage):
    """The program step editor's procedure field has a picker, and asks before saving a step whose procedure doesn't
    exist"""
    util.add_procedure(variable_storage, "picker_test_proc", "def picker_test_proc():\n    pass\n", "pyri")
    try:
        open_panel(webui, "Main")
        visible_button(webui, "Add Step").click()
        modal = webui.locator("#program_main_edit_step_modal")
        expect(modal).to_be_visible(timeout=30000)
        modal.locator(".program_main_select_procedure").click()
        answer_picker(webui, "picker_test_proc")
        expect(modal.locator("#program_main_edit_step_procedure")).to_have_value("picker_test_proc")

        modal.locator("#program_main_edit_step_procedure").fill("no_such_picker_proc")
        modal.locator("footer button", has_text="OK").click()
        confirm = webui.locator(".pyri-dialog-confirm")
        expect(confirm).to_contain_text("no_such_picker_proc", timeout=30000)
        confirm.locator(".pyri-dialog-cancel").click()
        expect(confirm).to_have_count(0)
        expect(modal).to_be_visible()
        modal.locator("footer button", has_text="Cancel").click()
        expect(modal).to_be_hidden()
    finally:
        variable_storage.delete_variable("procedure", "picker_test_proc")


def test_program_step_add_jump(webui, variable_storage):
    """The step editor's Add Jump form, over the step editor's b-modal, takes the keyboard (the modal must not take
    the focus back) and adds a jump to an existing step"""
    util.add_procedure(variable_storage, "jump_test_proc", "def jump_test_proc():\n    pass\n", "pyri")
    modal = webui.locator("#program_main_edit_step_modal")
    step_name = None
    try:
        open_panel(webui, "Main")
        visible_button(webui, "Add Step").click()
        expect(modal).to_be_visible(timeout=30000)
        step_name = modal.locator("#program_main_edit_step_name").input_value()
        modal.locator(".program_main_select_procedure").click()
        picker = webui.locator(".pyri-dialog-select")
        expect(picker).to_be_visible(timeout=30000)
        # Typed with the keyboard, not fill(): fill() sets the value even when the input doesn't have the focus
        webui.keyboard.type("jump_test_pr")
        expect(picker.locator(".pyri-dialog-input")).to_have_value("jump_test_pr")
        picker.locator('.pyri-dialog-select-item[data-name="jump_test_proc"]').dblclick()
        expect(picker).to_have_count(0)
        expect(modal.locator("#program_main_edit_step_procedure")).to_have_value("jump_test_proc")
        modal.locator("footer button", has_text="OK").click()
        expect(modal).to_be_hidden(timeout=30000)

        visible_button(webui, "Add Step").click()
        expect(modal).to_be_visible(timeout=30000)
        modal.locator(".program_main_add_jump").click()
        form = webui.locator(".pyri-dialog-form")
        expect(form).to_be_visible(timeout=30000)
        webui.keyboard.type("RETRY")
        expect(form.locator(".pyri-dialog-field-result input")).to_have_value("RETRY")
        step_select = form.locator(".pyri-dialog-field-step select")
        step_select.focus()
        expect(step_select).to_be_focused()
        step_select.select_option(step_name)
        form.locator(".pyri-dialog-ok").click()
        expect(form).to_have_count(0)
        expect(modal.locator("#program_main_edit_step_next_steps")).to_have_value(
            re.compile(f"RETRY jump {step_name}$")
        )
    finally:
        if modal.is_visible():
            modal.locator("footer button", has_text="Cancel").click()
            expect(modal).to_be_hidden()
        if step_name:  # Drop the unsaved step
            card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
            card.locator(".delete_step").click()
            expect(card).to_have_count(0)
        variable_storage.delete_variable("procedure", "jump_test_proc")


def _stored(variable_storage, device, name):
    try:
        return variable_storage.getf_variable_value(device, name).data
    except Exception:
        return None


def test_ctrl_s_saves_pyri_procedure(webui, variable_storage):
    """Ctrl+S in the PyRI editor saves the procedure, instead of opening the browser's save dialog"""
    name = "webui_ctrl_s_pyri"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        src = f'def {name}():\n    print("saved with ctrl-s")\n'
        frame.evaluate("src => setValue(src)", src)
        frame.locator(".monaco-editor .view-lines").click()
        webui.keyboard.press("Control+s")
        util.wait_for(
            lambda: _stored(variable_storage, "procedure", name) == src,
            timeout=30,
            message="Ctrl+S did not save the procedure",
        )
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_ctrl_s_saves_blockly_procedure(webui, variable_storage):
    """Ctrl+S in the Blockly editor saves the procedure"""
    name = "webui_ctrl_s_blockly"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New Blockly").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(
            webui, "/pyri_blockly_workspace.html", "blocklyReady()", f"getBlocklyJsonText().includes('{name}')"
        )
        procedure = {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "x": 20,
                        "y": 20,
                        "fields": {"NAME": name},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {
                                            "shadow": {
                                                "type": "text",
                                                "id": "text",
                                                "fields": {"TEXT": "saved with ctrl-s"},
                                            }
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        }
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(procedure))
        expect(frame.locator(".blocklyText", has_text="saved with ctrl-s").first).to_be_visible()
        # The workspace background, away from the blocks
        frame.locator("svg.blocklySvg").first.click(position={"x": 400, "y": 300})
        webui.keyboard.press("Control+s")
        util.wait_for(
            lambda: "saved with ctrl-s" in (_stored(variable_storage, "procedure", name) or ""),
            timeout=30,
            message="Ctrl+S did not save the procedure",
        )
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_ctrl_s_saves_main_program(webui, variable_storage):
    """Ctrl+S in the Main panel saves the program"""

    def stored_step_names():
        program = _stored(variable_storage, "program", "main")
        return [s.step_name for s in program.steps] if program is not None else []

    util.add_procedure(variable_storage, "ctrl_s_test_proc", "def ctrl_s_test_proc():\n    pass\n", "pyri")
    modal = webui.locator("#program_main_edit_step_modal")
    step_name = None
    try:
        open_panel(webui, "Main")
        visible_button(webui, "Add Step").click()
        expect(modal).to_be_visible(timeout=30000)
        step_name = modal.locator("#program_main_edit_step_name").input_value()
        modal.locator("#program_main_edit_step_procedure").fill("ctrl_s_test_proc")
        modal.locator("footer button", has_text="OK").click()
        expect(modal).to_be_hidden(timeout=30000)

        # A click on the panel's background moves the focus into the panel
        webui.locator("#program_main_panel .card-body", has_text="Start").first.click()
        webui.keyboard.press("Control+s")
        util.wait_for(lambda: step_name in stored_step_names(), timeout=30, message="Ctrl+S did not save the program")

        card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
        card.locator(".delete_step").click()
        expect(card).to_have_count(0)
        webui.keyboard.press("Control+s")
        util.wait_for(
            lambda: step_name not in stored_step_names(), timeout=30, message="Ctrl+S did not save the program"
        )
        step_name = None
    finally:
        if modal.is_visible():
            modal.locator("footer button", has_text="Cancel").click()
            expect(modal).to_be_hidden()
        if step_name:  # Drop the step, if the test failed before it did
            card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
            if card.count():
                card.locator(".delete_step").click()
        variable_storage.delete_variable("procedure", "ctrl_s_test_proc")


def close_tab(page, name):
    """Close the panel tab name, so the tabs of later tests don't overflow the tab bar"""
    title = page.locator(".lm_title", has_text=re.compile(f"^{re.escape(name)}( \u2022)?$"))
    tab = page.locator(".lm_tab", has=title)
    expect(tab).to_have_count(1)
    tab.locator(".lm_close_tab").click()
    expect(tab).to_have_count(0)


def tab_title(page, name):
    """The title of the panel tab name, with or without the unsaved-changes mark"""
    return page.locator(".lm_tab .lm_title", has_text=re.compile(f"^{re.escape(name)}( \u2022)?$")).first


def answer_save_first(page, yes):
    """Answer the "Save first?" dialog that Run shows for unsaved changes: Yes or Cancel"""
    dialog = page.locator(".pyri-dialog-confirm", has_text="Save first?")
    expect(dialog).to_be_visible(timeout=30000)
    expect(dialog.locator(".pyri-dialog-ok")).to_have_text("Yes")
    expect(dialog.locator(".pyri-dialog-cancel")).to_have_text("Cancel")
    dialog.locator(".pyri-dialog-ok" if yes else ".pyri-dialog-cancel").click()
    expect(dialog).to_have_count(0)


def test_pyri_editor_modified(webui, variable_storage):
    """The PyRI editor's tab shows unsaved changes, and Run asks "Save first?": Cancel runs nothing, Yes saves and
    runs"""
    name = "webui_modified_pyri"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        tab = tab_title(webui, name)
        expect(tab).to_have_text(name, timeout=30000)
        stored = _stored(variable_storage, "procedure", name)

        src = f'def {name}():\n    print("modified and " + "saved by run")\n'
        frame.evaluate("src => setValue(src)", src)
        expect(tab).to_have_text(f"{name} \u2022")

        visible_button(webui, "Run").click()
        answer_save_first(webui, yes=False)
        webui.wait_for_timeout(1000)
        assert _stored(variable_storage, "procedure", name) == stored
        expect(tab).to_have_text(f"{name} \u2022")

        visible_button(webui, "Run").click()
        answer_save_first(webui, yes=True)
        expect(tab).to_have_text(name, timeout=30000)
        assert _stored(variable_storage, "procedure", name) == src
        open_panel(webui, "Output")
        expect(webui.get_by_text("modified and saved by run").first).to_be_visible(timeout=60000)

        # Undoing back to the saved text clears the mark
        tab.click()
        frame.evaluate("src => setValue(src)", src + "# more\n")
        expect(tab).to_have_text(f"{name} \u2022")
        frame.evaluate("src => setValue(src)", src)
        expect(tab).to_have_text(name)
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_blockly_editor_modified(webui, variable_storage):
    """The Blockly editor's tab shows unsaved changes, and Run saves them after "Save first?" """
    name = "webui_modified_blockly"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New Blockly").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(
            webui, "/pyri_blockly_workspace.html", "blocklyReady()", f"getBlocklyJsonText().includes('{name}')"
        )
        tab = tab_title(webui, name)
        # Loading the procedure is not a change
        webui.wait_for_timeout(1000)
        expect(tab).to_have_text(name)

        procedure = {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "x": 20,
                        "y": 20,
                        "fields": {"NAME": name},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {
                                            "shadow": {
                                                "type": "text",
                                                "id": "text",
                                                "fields": {"TEXT": "blockly saved by run"},
                                            }
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        }
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(procedure))
        expect(tab).to_have_text(f"{name} \u2022", timeout=30000)

        visible_button(webui, "Run").click()
        answer_save_first(webui, yes=True)
        expect(tab).to_have_text(name, timeout=30000)
        assert "blockly saved by run" in _stored(variable_storage, "procedure", name)
        open_panel(webui, "Output")
        expect(webui.get_by_text("blockly saved by run").first).to_be_visible(timeout=60000)
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_main_program_modified(webui, variable_storage):
    """The Main panel's tab shows unsaved changes, and Run asks "Save first?"; Cancel neither saves nor runs"""
    util.add_procedure(variable_storage, "modified_test_proc", "def modified_test_proc():\n    pass\n", "pyri")
    modal = webui.locator("#program_main_edit_step_modal")
    step_name = None
    stored = _stored(variable_storage, "program", "main")
    stored_names = [s.step_name for s in stored.steps] if stored is not None else None
    try:
        open_panel(webui, "Main")
        tab = tab_title(webui, "Main")
        expect(tab).to_have_text("Main")
        visible_button(webui, "Add Step").click()
        expect(modal).to_be_visible(timeout=30000)
        step_name = modal.locator("#program_main_edit_step_name").input_value()
        modal.locator("#program_main_edit_step_procedure").fill("modified_test_proc")
        modal.locator("footer button", has_text="OK").click()
        expect(modal).to_be_hidden(timeout=30000)
        expect(tab).to_have_text("Main \u2022")

        for button in ["Run", "Step One"]:
            visible_button(webui, button).click()
            answer_save_first(webui, yes=False)
        webui.wait_for_timeout(1000)
        stored = _stored(variable_storage, "program", "main")
        assert ([s.step_name for s in stored.steps] if stored is not None else None) == stored_names

        # Deleting the new step is back to the saved program
        card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
        card.locator(".delete_step").click()
        expect(card).to_have_count(0)
        step_name = None
        expect(tab).to_have_text("Main")
    finally:
        if modal.is_visible():
            modal.locator("footer button", has_text="Cancel").click()
            expect(modal).to_be_hidden()
        if step_name:
            card = webui.locator("#program_main_panel .card", has=webui.locator(".card-header", has_text=step_name))
            if card.count():
                card.locator(".delete_step").click()
        variable_storage.delete_variable("procedure", "modified_test_proc")


def _run_in_thread(sandbox, name):
    """Run a procedure in a thread: {"res": status} or {"error": exception} when the thread ends"""
    import threading

    result = {}

    def run():
        try:
            result["res"] = util.run_procedure(sandbox, name, timeout=60)
        except Exception as e:
            result["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def _execution_highlight(frame):
    return json.loads(frame.evaluate("() => getExecutionHighlight()"))


def _highlight_in_themes(frame, class_name, pyri_logs, label):
    """The highlighted line's background in Monaco's light, dark and high contrast themes: it follows each theme, and
    is visible in all of them. Screenshots go to the logs."""
    backgrounds = {}
    try:
        for theme in ["vs", "vs-dark", "hc-black"]:
            frame.evaluate("theme => monaco.editor.setTheme(theme)", theme)
            frame.wait_for_timeout(100)
            backgrounds[theme] = frame.evaluate(
                "cls => getComputedStyle(document.querySelector('.' + cls)).backgroundColor", class_name
            )
            frame.locator("body").screenshot(path=str(pyri_logs / f"exec_highlight_{label}_{theme}.png"))
    finally:
        frame.evaluate("() => monaco.editor.setTheme('vs-dark')")
    for theme, bg in backgrounds.items():
        assert bg not in ("", "transparent", "rgba(0, 0, 0, 0)"), f"{class_name} has no background in {theme}"
    assert backgrounds["vs"] != backgrounds["vs-dark"], backgrounds
    if class_name == "pyri-exec-current":
        # Yellow in every theme (red is for errors)
        for theme, bg in backgrounds.items():
            # rgb(r, g, b) or color(srgb r g b / a): compare the channels, whatever their scale
            r, g, b = [float(x) for x in re.findall(r"[\d.]+", bg.replace("srgb", ""))[:3]]
            assert r > b and g > b, f"{class_name} is not yellow in {theme}: {bg}"
    return backgrounds


def test_pyri_editor_execution_highlight(webui, variable_storage, sandbox, pyri_logs):
    """The PyRI editor highlights the running line, and the line of an error"""
    name = "webui_exec_highlight"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        src = f'def {name}():\n    print("start")\n    time_wait(6)\n    print("end")\n'
        util.add_procedure(variable_storage, name, src, "pyri")
        frame.evaluate("src => setValue(src)", src)
        t, result = _run_in_thread(sandbox, name)
        h = util.wait_for(
            lambda: (lambda h: h["kind"] == "running" and h["line"] == 3 and h)(_execution_highlight(frame)),
            timeout=20,
            message="line 3 highlighted while running",
        )
        assert "pyri-exec-current" in h["classes"]["3"]
        expect(frame.locator(".pyri-exec-current").first).to_be_attached()
        _highlight_in_themes(frame, "pyri-exec-current", pyri_logs, "current")
        t.join(30)
        assert "error" not in result, result
        util.wait_for(lambda: _execution_highlight(frame)["kind"] is None, 20, "highlight cleared after the run")

        src = f'def {name}():\n    x = 1\n    raise ValueError("highlight boom")\n'
        util.add_procedure(variable_storage, name, src, "pyri")
        frame.evaluate("src => setValue(src)", src)
        t, result = _run_in_thread(sandbox, name)
        t.join(30)
        assert "highlight boom" in str(result.get("error"))
        h = util.wait_for(
            lambda: (lambda h: h["kind"] == "error" and h)(_execution_highlight(frame)), 20, "error highlighted"
        )
        assert h["line"] == 3 and "pyri-exec-error" in h["classes"]["3"]
        _highlight_in_themes(frame, "pyri-exec-error", pyri_logs, "error")
        # An edit clears the error mark
        frame.evaluate("() => editor.trigger('test', 'type', {text: ' '})")
        util.wait_for(lambda: _execution_highlight(frame)["kind"] is None, 10, "error mark cleared by an edit")
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_blockly_editor_execution_highlight(webui, variable_storage, sandbox):
    """The Blockly editor highlights the running block, and puts a warning on the block of an error"""
    name = "webui_exec_highlight_blockly"

    def procedure(block):
        return {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "x": 20,
                        "y": 20,
                        "fields": {"NAME": name},
                        "inputs": {"STACK": {"block": block}},
                    }
                ],
            }
        }

    def block_state(block_id):
        return frame.evaluate(
            """id => { const b = blockly_workspace.getBlockById(id);
                       return b ? { highlighted: b.getSvgRoot().classList.contains("blocklyHighlighted"),
                                    warning: b.getIcon ? !!b.getIcon("warning") : !!b.warning } : null; }""",
            block_id,
        )

    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New Blockly").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(
            webui, "/pyri_blockly_workspace.html", "blocklyReady()", f"getBlocklyJsonText().includes('{name}')"
        )
        p = procedure({"type": "time_wait", "id": "wait", "fields": {"WAIT_TIME": 4}})
        util.add_procedure(variable_storage, name, p, "blockly")
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(p))
        t, result = _run_in_thread(sandbox, name)
        util.wait_for(lambda: (block_state("wait") or {}).get("highlighted"), 20, "wait block highlighted")
        t.join(30)
        assert "error" not in result, result
        util.wait_for(lambda: not block_state("wait")["highlighted"], 20, "highlight cleared after the run")

        # An error in a block: the block gets a warning
        division = {
            "type": "math_arithmetic",
            "id": "div",
            "fields": {"OP": "DIVIDE"},
            "inputs": {
                "A": {"shadow": {"type": "math_number", "fields": {"NUM": 1}}},
                "B": {"shadow": {"type": "math_number", "fields": {"NUM": 0}}},
            },
        }
        p = procedure({"type": "text_print", "id": "bad_print", "inputs": {"TEXT": {"block": division}}})
        util.add_procedure(variable_storage, name, p, "blockly")
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(p))
        t, result = _run_in_thread(sandbox, name)
        t.join(30)
        assert "error" in result, result
        util.wait_for(lambda: (block_state("bad_print") or {}).get("warning"), 20, "warning on the failing block")
    finally:
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


DEBUG_CLIENT = "browser-test"

UM_WEB_DBG = """from pyri.user_module import sandbox_function


@sandbox_function
def um_web_dbg_add(a, b):
    total = a + b
    return total
"""


def _debug_pane(page):
    return page.locator(".pyri-debug-pane:visible")


def _debug_variable(page, path):
    """The value shown for a variable in the visible Variables pane, or None"""
    row = _debug_pane(page).locator(f'.pyri-debug-variable[data-path="{path}"]')
    if row.count() == 0:
        return None
    return row.first.locator(".pyri-debug-variable-value").inner_text()


def _wait_paused_at(page, text):
    banner = page.locator(".pyri-debug-banner:visible")
    expect(banner).to_be_visible(timeout=30000)
    expect(banner.locator(".pyri-debug-location")).to_have_text(text, timeout=30000)
    expect(banner).to_contain_text("robot motion is not held")
    return banner


def test_pyri_editor_step_banner_and_variables(webui, variable_storage, sandbox, pyri_logs):
    """The PyRI editor's Step button runs the procedure paused, then steps line by line over a user module call;
    the banner shows where it is paused, and the Variables pane the procedure's locals. Continue ends the run, and
    a breakpoint set by a debugger (as the VS Code adapter does) shows "(by debugger)" """
    name = "webui_step_pyri"
    util.add_user_module(variable_storage, "um_web_dbg", UM_WEB_DBG)
    debug = sandbox.get_debug()
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        src = f"def {name}():\n    a = 10\n    b = um_web_dbg_add(a, 5)\n    items = [a, b]\n    print(b)\n"
        frame.evaluate("src => setValue(src)", src)
        step = webui.locator(".pyri-debug-step:visible")
        expect(step).to_have_count(1)
        # From idle: save first, then run paused before the first line
        step.click()
        answer_save_first(webui, True)
        _wait_paused_at(webui, f"{name}:2")
        expect(webui.locator(".pyri-debug-by-debugger:visible")).to_have_count(0)
        h = util.wait_for(
            lambda: (lambda h: h["kind"] == "paused" and h)(_execution_highlight(frame)), 20, "paused highlight"
        )
        assert h["line"] == 2
        expect(_debug_pane(webui).locator(".pyri-debug-variables-message")).to_have_text("No variables")
        step.click()
        _wait_paused_at(webui, f"{name}:3")
        util.wait_for(lambda: _debug_variable(webui, "locals/a") == "10", 20, "a in the Variables pane")
        # The user module call is stepped over
        step.click()
        _wait_paused_at(webui, f"{name}:4")
        util.wait_for(lambda: _debug_variable(webui, "locals/b") == "15", 20, "b in the Variables pane")
        step.click()
        _wait_paused_at(webui, f"{name}:5")
        util.wait_for(lambda: _debug_variable(webui, "locals/items") == "[10, 15]", 20, "items")
        # A list expands one level
        _debug_pane(webui).locator('.pyri-debug-variable[data-path="locals/items"] span').first.click()
        util.wait_for(lambda: _debug_variable(webui, "locals/items/#1") == "15", 20, "items expanded")
        webui.screenshot(path=str(pyri_logs / "debug_pyri_paused.png"))
        webui.locator(".pyri-debug-continue:visible").click()
        expect(webui.locator(".pyri-debug-banner:visible")).to_have_count(0, timeout=30000)
        util.wait_for(lambda: _execution_highlight(frame)["kind"] is None, 20, "highlight cleared after the run")

        # A debugger's breakpoint pauses a run from the Run button
        assert list(debug.setf_breakpoints(DEBUG_CLIENT, "procedure", name, [4], [])) == [4]
        visible_button(webui, "Run").click()
        _wait_paused_at(webui, f"{name}:4")
        expect(webui.locator(".pyri-debug-by-debugger:visible")).to_have_count(1)
        # Stop in the banner stops the run
        webui.locator(".pyri-debug-stop:visible").click()
        expect(webui.locator(".pyri-debug-banner:visible")).to_have_count(0, timeout=30000)
        util.wait_for(lambda: _execution_highlight(frame)["kind"] == "stopped", 20, "stopped")
        # With the breakpoints cleared (the debugger detached), the run goes through
        debug.clear_breakpoints(DEBUG_CLIENT)
        res = util.run_procedure(sandbox, name, timeout=30)
        assert list(res.printed) == ["15"]
    finally:
        sandbox.stop_all()  # A failure may leave the run paused
        try:
            debug.clear_breakpoints(DEBUG_CLIENT)
        except Exception:
            pass
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)
        variable_storage.delete_variable("user_module", "um_web_dbg")


def test_pyri_editor_step_pauses_running(webui, variable_storage, sandbox):
    """Step while a procedure runs pauses it; Continue lets it finish"""
    name = "webui_step_pause"
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        src = f"def {name}():\n    n = 0\n    while n < 40:\n        n = n + 1\n        time_wait(0.1)\n"
        util.add_procedure(variable_storage, name, src, "pyri")
        frame.evaluate("src => setValue(src)", src)
        t, result = _run_in_thread(sandbox, name)
        util.wait_for(lambda: _execution_highlight(frame)["kind"] == "running", 20, "running")
        webui.locator(".pyri-debug-step:visible").click()
        banner = webui.locator(".pyri-debug-banner:visible")
        expect(banner).to_be_visible(timeout=30000)
        expect(banner.locator(".pyri-debug-location")).to_have_text(re.compile(f"^{name}:[345]$"))
        util.wait_for(lambda: _debug_variable(webui, "locals/n") is not None, 20, "n in the Variables pane")
        webui.locator(".pyri-debug-continue:visible").click()
        t.join(30)
        assert "error" not in result, result
    finally:
        sandbox.stop_all()  # A failure may leave the run paused
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_blockly_editor_step_uses_blockly_names(webui, variable_storage, sandbox):
    """The Blockly editor's Step button steps block by block, and the Variables pane shows the workspace's variables
    by their Blockly names ("my var" is my_var in Python, "print" is print2), without generator helpers"""
    name = "webui_step_blockly"
    p = {
        "blocks": {
            "languageVersion": 0,
            "blocks": [
                {
                    "type": "procedures_defnoreturn",
                    "id": "proc",
                    "x": 20,
                    "y": 20,
                    "fields": {"NAME": name},
                    "inputs": {
                        "STACK": {
                            "block": {
                                "type": "variables_set",
                                "id": "set1",
                                "fields": {"VAR": {"id": "v1"}},
                                "inputs": {"VALUE": {"block": {"type": "math_number", "fields": {"NUM": 5}}}},
                                "next": {
                                    "block": {
                                        "type": "variables_set",
                                        "id": "set2",
                                        "fields": {"VAR": {"id": "v2"}},
                                        "inputs": {"VALUE": {"block": {"type": "math_number", "fields": {"NUM": 7}}}},
                                    }
                                },
                            }
                        }
                    },
                }
            ],
        },
        "variables": [{"name": "my var", "id": "v1"}, {"name": "print", "id": "v2"}],
    }

    def highlighted(block_id):
        return frame.evaluate(
            """id => { const b = blockly_workspace.getBlockById(id);
                       return !!b && b.getSvgRoot().classList.contains("blocklyHighlighted"); }""",
            block_id,
        )

    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New Blockly").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(
            webui, "/pyri_blockly_workspace.html", "blocklyReady()", f"getBlocklyJsonText().includes('{name}')"
        )
        util.add_procedure(variable_storage, name, p, "blockly")
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(p))
        visible_button(webui, "Save").click()
        step = webui.locator(".pyri-debug-step:visible")
        step.click()
        _wait_paused_at(webui, name)
        # Paused on the procedure's block, before its first statement
        util.wait_for(lambda: highlighted("proc"), 20, "the procedure block highlighted")
        step.click()
        util.wait_for(lambda: highlighted("set1"), 20, "set1 highlighted")
        step.click()
        util.wait_for(lambda: highlighted("set2"), 20, "set2 highlighted")
        util.wait_for(lambda: _debug_variable(webui, "locals/my_var") == "5", 20, "my var in the Variables pane")
        names = _debug_pane(webui).locator(".pyri-debug-variable-name").all_inner_texts()
        assert "my var" in names
        assert set(names) <= {"my var", "print"}, names
        webui.locator(".pyri-debug-continue:visible").click()
        expect(webui.locator(".pyri-debug-banner:visible")).to_have_count(0, timeout=30000)
    finally:
        sandbox.stop_all()  # A failure may leave the run paused
        close_tab(webui, name)
        variable_storage.delete_variable("procedure", name)


def test_pyri_editor_globals_and_devices_buttons(webui, sim_devices, variable_storage):
    """The PyRI editor's Globals and Devices buttons insert code that names a picked global or device"""
    util.add_global(variable_storage, "picker_test_global", "double", 1.5)
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, "webui_picker_test")
        frame = editor_frame_with(
            webui, "/pyri_editor.html", "editorReady()", "getValue().includes('def webui_picker_test')"
        )
        frame.evaluate("src => setValue(src)", "")

        webui.locator(".insert_global:visible").click()
        answer_picker(webui, "picker_test_global")
        answer_form_select(webui, "kind", "get")
        frame.wait_for_function("getValue().includes('global_variable_get(\"picker_test_global\")')", timeout=30000)

        frame.evaluate("src => setValue(src)", "")
        webui.locator(".insert_global:visible").click()
        answer_picker(webui, "picker_test_global")
        answer_form_select(webui, "kind", "add")
        frame.wait_for_function(
            'getValue().includes(\'global_variable_add("picker_test_global", "number", 1.5, "normal", None)\')',
            timeout=30000,
        )

        frame.evaluate("src => setValue(src)", "")
        webui.locator(".insert_device:visible").click()
        answer_picker(webui, "robot")
        frame.wait_for_function("getValue().includes('\"robot\"')", timeout=30000)
    finally:
        variable_storage.delete_variable("globals", "picker_test_global")


def test_pyri_editor_insert_procedure(webui, variable_storage):
    """The Insert Function dialog's Procedures toggle lists the stored procedures, except the one being edited, and
    inserts a call of the picked one. The A-Z toggle lists functions and procedures alphabetically."""
    target, name = "webui_insert_target", "webui_insert_caller"
    util.add_procedure(
        variable_storage, target, f'def {target}(count, label):\n    """Insert target doc"""\n    pass\n', "pyri"
    )
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New PyRI").click()
        answer_prompt(webui, name)
        frame = editor_frame_with(webui, "/pyri_editor.html", "editorReady()", f"getValue().includes('def {name}')")
        frame.evaluate("src => setValue(src)", "")

        visible_button(webui, "Insert Function").click()
        modal = webui.locator("#insert-function-modal:visible")
        expect(modal.locator(".pyri-insert-function-mode-functions")).to_have_class(re.compile("active"))
        modal.locator(".pyri-insert-function-mode-procedures").click()
        select = modal.locator("select")
        expect(select.locator("option", has_text=f"{target}(count, label)")).to_have_count(1, timeout=30000)
        expect(select.locator("option", has_text=f"{name}(")).to_have_count(0)

        def option_values():
            return select.locator("option").evaluate_all("os => os.map(o => o.value)")

        sorted_button = modal.locator(".pyri-insert-function-sorted")
        sorted_button.click()
        expect(sorted_button).to_have_class(re.compile("active"))
        values = option_values()
        assert values == sorted(values, key=lambda n: (n.lower(), n))
        modal.locator(".pyri-insert-function-mode-functions").click()
        expect(select.locator("option", has_text=f"{target}(")).to_have_count(0, timeout=30000)
        values = option_values()
        assert len(values) > 1 and values == sorted(values, key=lambda n: (n.lower(), n))
        sorted_button.click()
        expect(sorted_button).not_to_have_class(re.compile("active"))
        modal.locator(".pyri-insert-function-mode-procedures").click()
        expect(select.locator("option", has_text=f"{target}(count, label)")).to_have_count(1, timeout=30000)
        select.select_option(target)
        expect(modal).to_contain_text("Insert target doc")

        # The filter box lists only the items containing every word typed, and keeps the selection it still lists; its
        # trash button clears it
        filter_box = modal.locator(".pyri-insert-function-filter")
        filter_box.fill("INSERT_TARGET  count")
        expect(select.locator("option")).to_have_count(1)
        expect(select).to_have_value(target)
        filter_box.fill("no_such_procedure_xyz")
        expect(select.locator("option")).to_have_count(0)
        expect(modal.locator(".pyri-insert-function-doc")).not_to_contain_text("Insert target doc")
        modal.locator(".pyri-insert-function-filter-clear").click()
        expect(filter_box).to_have_value("")
        expect(filter_box).to_be_focused()
        expect(select.locator("option", has_text=f"{target}(count, label)")).to_have_count(1)
        filter_box.fill("insert_target")
        select.select_option(target)
        expect(modal).to_contain_text("Insert target doc")
        assert_modal_in_window(webui, modal)
        modal.locator("button", has_text="Insert").click()
        frame.wait_for_function(f"getValue().includes('{target}(count, label)')", timeout=30000)

        # Reopened, the dialog starts unfiltered, with the filter box focused
        visible_button(webui, "Insert Function").click()
        expect(filter_box).to_be_focused()
        expect(filter_box).to_have_value("")
        expect(select.locator("option", has_text=f"{target}(count, label)")).to_have_count(1, timeout=30000)
        modal.locator("button", has_text="Cancel").click()
    finally:
        if webui.locator("#insert-function-modal:visible").count():
            webui.keyboard.press("Escape")  # A failure may leave the dialog open, over the tabs
        close_tab(webui, name)
        for n in (target, name):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass


def test_blockly_global_name_picker(webui, variable_storage, pyri_logs):
    """Clicking a Blockly global variable name field opens the name picker; the picked name is saved and compiled"""
    util.add_global(variable_storage, "picker_blockly_global", "string", "picked by the Blockly name picker")
    try:
        open_panel(webui, "Procedures")
        visible_button(webui, "New Blockly").click()
        answer_prompt(webui, "webui_blockly_picker_test")
        frame = editor_frame_with(
            webui,
            "/pyri_blockly_workspace.html",
            "blocklyReady()",
            "getBlocklyJsonText().includes('webui_blockly_picker_test')",
        )
        procedure = {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "x": 20,
                        "y": 20,
                        "fields": {"NAME": "webui_blockly_picker_test"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {
                                            "block": {
                                                "type": "global_variable_get",
                                                "id": "get",
                                                "fields": {"NAME": "global_name"},
                                            }
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        }
        frame.evaluate("src => setBlocklyJsonText(src)", json.dumps(procedure))
        frame.locator(".blocklyText", has_text="global_name").first.click()
        answer_picker(webui, "picker_blockly_global", screenshot=pyri_logs / "blockly_name_picker.png")
        frame.wait_for_function("getBlocklyJsonText().includes('picker_blockly_global')", timeout=30000)
        expect(frame.locator(".blocklyText", has_text="picker_blockly_global").first).to_be_visible()
        visible_button(webui, "Save").click()
        webui.wait_for_timeout(1000)
        visible_button(webui, "Run").click()
        open_panel(webui, "Output")
        expect(webui.get_by_text("picked by the Blockly name picker").first).to_be_visible(timeout=60000)
    finally:
        variable_storage.delete_variable("globals", "picker_blockly_global")


def _dialog(webui, kind):
    dialog = webui.locator(f".pyri-dialog-{kind}")
    expect(dialog).to_be_visible(timeout=60000)
    return dialog


def _select_global(webui, name):
    row = webui.locator("tr:visible", has=exact_cell(webui, name))
    row.locator("input[name=btSelectItem]").check()


def test_globals_export_import(webui, variable_storage, pyri_logs, tmp_path):
    """Globals → Export saves the selected globals to a file (downloaded); Import reads a file (picked), shows what
    it would do, and imports it. A csv file needs the data type"""
    vec = np.array([1 / 3, 2.0, 1e-300])
    try:
        util.add_global(variable_storage, "web_xfer_vec", "double[]", vec)
        util.add_global(variable_storage, "web_xfer_text", "string", "hello\nworld")
        open_panel(webui, "Globals")
        expect(exact_cell(webui, "web_xfer_vec")).to_have_count(1, timeout=30000)
        _select_global(webui, "web_xfer_vec")
        _select_global(webui, "web_xfer_text")
        visible_button(webui, "Export").click()
        dialog = _form(webui)
        dialog.locator(".pyri-dialog-field-format select").select_option("rr-json-b64")
        dialog.locator(".pyri-dialog-field-filename input").fill("web_xfer.json")
        webui.screenshot(path=pyri_logs / "globals_export_dialog.png")
        with webui.expect_download(timeout=60000) as d:
            dialog.locator(".pyri-dialog-ok").click()
        path = tmp_path / "web_xfer.json"
        d.value.save_as(path)
        assert d.value.suggested_filename == "web_xfer.json"
        doc = json.loads(path.read_text())
        assert set(doc["$value"]) == {"web_xfer_vec", "web_xfer_text"}
        assert "$b64value" in doc["$value"]["web_xfer_vec"]

        for n in ("web_xfer_vec", "web_xfer_text"):
            variable_storage.delete_variable("globals", n)
        expect(exact_cell(webui, "web_xfer_vec")).to_have_count(0, timeout=30000)

        with webui.expect_file_chooser(timeout=60000) as fc:
            visible_button(webui, "Import").click()
        fc.value.set_files(str(path))
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-field-format select")).to_have_value("rr-json")
        webui.screenshot(path=pyri_logs / "globals_import_dialog.png")
        dialog.locator(".pyri-dialog-ok").click()
        confirm = _dialog(webui, "confirm")
        expect(confirm.locator(".pyri-dialog-message")).to_contain_text("Would add web_xfer_text (string)")
        webui.screenshot(path=pyri_logs / "globals_import_confirm.png")
        confirm.locator(".pyri-dialog-ok").click()
        alert = _dialog(webui, "alert")
        expect(alert.locator(".pyri-dialog-message")).to_contain_text("Added web_xfer_vec (double[])")
        alert.locator(".pyri-dialog-ok").click()
        expect(exact_cell(webui, "web_xfer_vec")).to_have_count(1, timeout=30000)
        np.testing.assert_array_equal(variable_storage.getf_variable_value("globals", "web_xfer_vec").data, vec)
        assert variable_storage.getf_variable_value("globals", "web_xfer_text").data == "hello\nworld"

        # A csv file: the data type is needed; without it the form shows again
        with webui.expect_file_chooser(timeout=60000) as fc:
            visible_button(webui, "Import").click()
        fc.value.set_files(files=[{"name": "web_xfer_mat.csv", "mimeType": "text/csv", "buffer": b"1,2\n3,4\n"}])
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-field-format select")).to_have_value("csv")
        expect(dialog.locator(".pyri-dialog-field-name input")).to_have_value("web_xfer_mat")
        dialog.locator(".pyri-dialog-ok").click()
        dialog = _form(webui)
        expect(dialog.locator(".pyri-dialog-error")).to_contain_text("data type", timeout=30000)
        dialog.locator(".pyri-dialog-field-datatype select").select_option("int32[*]")
        dialog.locator(".pyri-dialog-ok").click()
        # A csv file has no doc, tags, ...: the details form (defaults)
        details = webui.locator(".pyri-dialog-form", has=webui.locator(".pyri-dialog-field-persistence"))
        expect(details).to_be_visible(timeout=30000)
        details.locator(".pyri-dialog-ok").click()
        _dialog(webui, "confirm").locator(".pyri-dialog-ok").click()
        _dialog(webui, "alert").locator(".pyri-dialog-ok").click()
        expect(exact_cell(webui, "web_xfer_mat")).to_have_count(1, timeout=30000)
        v = variable_storage.getf_variable_value("globals", "web_xfer_mat").data
        assert v.dtype == np.int32 and v.tolist() == [[1, 2], [3, 4]]
    finally:
        for n in ("web_xfer_vec", "web_xfer_text", "web_xfer_mat"):
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass


def test_globals_import_from_elsewhere(webui, variable_storage, pyri_logs):
    """Import files that another Robot Raconteur program wrote: a map of values (one global per entry, with the
    details asked for), and plain JSON (the data type asked for)"""
    names = ("web_raw_a", "web_raw_b", "web_raw_plain")
    raw_map = {
        "$type": "varvalue{string}",
        "$value": {"web_raw_a": {"$type": "double", "$value": 1.5}, "web_raw_b": {"$type": "string", "$value": "x"}},
    }
    try:
        open_panel(webui, "Globals")
        with webui.expect_file_chooser(timeout=60000) as fc:
            visible_button(webui, "Import").click()
        fc.value.set_files(
            files=[{"name": "web_raw.json", "mimeType": "application/json", "buffer": json.dumps(raw_map).encode()}]
        )
        _form(webui).locator(".pyri-dialog-ok").click()
        details = webui.locator(".pyri-dialog-form", has=webui.locator(".pyri-dialog-field-split"))
        expect(details).to_be_visible(timeout=30000)
        expect(details.locator(".pyri-dialog-field-split select")).to_have_value("split")
        details.locator(".pyri-dialog-field-doc input").fill("from elsewhere")
        details.locator(".pyri-dialog-field-persistence select").select_option("temporary")
        webui.screenshot(path=pyri_logs / "globals_import_details.png")
        details.locator(".pyri-dialog-ok").click()
        confirm = _dialog(webui, "confirm")
        expect(confirm.locator(".pyri-dialog-message")).to_contain_text("Would add web_raw_b (string)")
        confirm.locator(".pyri-dialog-ok").click()
        _dialog(webui, "alert").locator(".pyri-dialog-ok").click()
        expect(exact_cell(webui, "web_raw_a")).to_have_count(1, timeout=30000)
        info = variable_storage.getf_variable_info("globals", "web_raw_a")
        assert info.doc == "from elsewhere" and int(info.persistence) == 0
        assert variable_storage.getf_variable_value("globals", "web_raw_b").data == "x"

        # Plain JSON: the name picker asks for the data type (any type can be typed)
        with webui.expect_file_chooser(timeout=60000) as fc:
            visible_button(webui, "Import").click()
        fc.value.set_files(
            files=[{"name": "web_raw_plain.json", "mimeType": "application/json", "buffer": b"[1, 2, 3]"}]
        )
        _form(webui).locator(".pyri-dialog-ok").click()
        answer_picker(webui, "int16[]", listed=False)
        details = webui.locator(".pyri-dialog-form", has=webui.locator(".pyri-dialog-field-persistence"))
        expect(details).to_be_visible(timeout=30000)
        details.locator(".pyri-dialog-ok").click()
        confirm = _dialog(webui, "confirm")
        expect(confirm.locator(".pyri-dialog-message")).to_contain_text("Would add web_raw_plain (int16[])")
        confirm.locator(".pyri-dialog-ok").click()
        _dialog(webui, "alert").locator(".pyri-dialog-ok").click()
        v = variable_storage.getf_variable_value("globals", "web_raw_plain").data
        assert v.dtype == np.int16 and v.tolist() == [1, 2, 3]
    finally:
        for n in names:
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass


_COMPRESSED_IMAGE = "com.robotraconteur.image.CompressedImage"


def _image_editor(webui):
    """The open image editor, once its image is loaded"""
    modal = webui.locator("#pyri_image_editor")
    expect(modal).to_be_visible(timeout=60000)
    expect(modal.locator(".pyri-image-editor-save")).to_be_enabled(timeout=60000)
    expect(modal.locator(".tui-image-editor-canvas-container canvas").first).to_be_visible(timeout=30000)
    return modal


def _run_editor(webui, script):
    """Run script(editor), a JavaScript function, on the open editor's TOAST UI ImageEditor"""
    return webui.locator("#pyri_image_editor_el").evaluate(f"async el => await ({script})(el.pyriImageEditor)")


def _stored_image(variable_storage, name):
    return variable_storage.getf_variable_value("globals", name).data


def _wait_for_image(webui, variable_storage, name, size, timeout_ms=30000):
    for _ in range(timeout_ms // 200):
        try:
            img = _stored_image(variable_storage, name)
            if (img.image_info.width, img.image_info.height) == size:
                return img
        except Exception:
            pass
        webui.wait_for_timeout(200)
    assert False, f"{name} is not {size}"


def test_dialogs_fit_small_window(webui, sim_devices, variable_storage):
    """At a small (720 px) window, the full-window dialogs and their buttons fit in it: Device Info, and the Image
    Template and Image ROI dialogs, whose cropper takes the space left. Those two still create their variables."""
    arr = np.zeros((480, 640, 3), dtype=np.uint8)
    names = ["web_fit_img", "web_fit_template", "web_fit_roi"]
    util.add_global(
        variable_storage, names[0], _COMPRESSED_IMAGE, util.compressed_image(variable_storage, arr), ["kind:image"]
    )
    webui.set_viewport_size({"width": 1400, "height": 720})
    try:
        open_panel(webui, "Devices")
        webui.locator(".device_list_info:visible").first.click()
        modal = webui.locator("#device-info-modal")
        expect(modal).to_be_visible(timeout=30000)
        expect(modal).to_contain_text("Root Object Type", timeout=30000)
        assert_modal_in_window(webui, modal)
        assert_body_scrolls_once(modal, overflows=False)
        modal.locator(".modal-footer button", has_text="Close").click()
        expect(modal).to_be_hidden(timeout=30000)

        for type_label, modal_id, name in (
            ("Image Template", "new_image_template", names[1]),
            ("Image ROI", "new_image_roi", names[2]),
        ):
            open_panel(webui, "Globals")
            visible_button(webui, "New Variable").click()
            new_variable = webui.locator("#new_variable_modal")
            expect(new_variable).to_be_visible(timeout=30000)
            new_variable.locator("#new-variable-type-select").select_option(label=type_label)
            new_variable.locator("#new-variable-name-input").fill(name)
            new_variable.locator("button", has_text="Create").click()
            expect(new_variable).to_be_hidden(timeout=30000)
            modal = webui.locator(f"#{modal_id}")
            expect(modal).to_be_visible(timeout=60000)
            modal.locator("#image-select").select_option(names[0])
            cropper = modal.locator(".cropper-container")
            expect(cropper).to_be_visible(timeout=30000)
            assert_modal_in_window(webui, modal)
            body, crop, buttons = (
                modal.locator(s).bounding_box()
                for s in (".modal-body", ".cropper-container", ".pyri-image-crop-buttons")
            )
            assert crop["height"] > 100, crop
            assert buttons["y"] + buttons["height"] <= body["y"] + body["height"] + 1, (buttons, body)
            modal.locator(".modal-footer button", has_text="OK").click()
            expect(modal).to_have_count(0, timeout=30000)
            util.wait_for(
                lambda: _global_exists(variable_storage, name),
                timeout=30,
                message=f"{name} was not created",
            )
    finally:
        webui.set_viewport_size({"width": 1400, "height": 900})
        for n in names:
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass


def _global_exists(variable_storage, name):
    try:
        variable_storage.getf_variable_info("globals", name)
        return True
    except Exception:
        return False


def test_image_editor(webui, variable_storage, pyri_logs, tmp_path):
    """Image globals open in the image editor (TOAST UI Image Editor): Save replaces the image, Save as New adds one,
    Cancel asks before discarding changes, and New Variable > Image starts from a blank image. Export saves an image
    as a PNG file"""
    names = ["web_img", "web_img_new", "web_img_blank"]
    arr = np.zeros((30, 50, 3), dtype=np.uint8)
    arr[:, :25] = (255, 0, 0)
    try:
        util.add_global(
            variable_storage, "web_img", _COMPRESSED_IMAGE, util.compressed_image(variable_storage, arr), ["kind:image"]
        )
        _edit_global(webui, "web_img")
        modal = _image_editor(webui)
        expect(modal.locator(".pyri-image-editor-size")).to_have_text("50 × 30")
        expect(modal.locator("select.pyri-image-editor-format")).to_have_value("png")
        # The menus work: Draw opens its submenu
        modal.locator(".tie-btn-draw").click()
        expect(modal.locator(".tui-image-editor-submenu > .tui-image-editor-menu-draw")).to_be_visible(timeout=10000)
        webui.screenshot(path=pyri_logs / "image_editor.png")
        # Every icon is drawn: the editor's references resolve to the sprites in the dialog (tui-image-editor's, and
        # the zoom icons its sprites miss)
        unresolved = modal.evaluate(
            """el => [...new Set([...el.querySelectorAll(".tui-image-editor-container use")]
                .map(u => u.getAttribute("xlink:href") || u.getAttribute("href") || "")
                .filter(h => !h.startsWith("#") || !document.getElementById(h.slice(1))))]"""
        )
        assert unresolved == []
        _run_editor(webui, "e => e.rotate(90)")
        expect(modal.locator(".pyri-image-editor-size")).to_have_text("30 × 50", timeout=10000)
        modal.locator(".pyri-image-editor-save").click()
        expect(modal).to_be_hidden(timeout=30000)
        img = _wait_for_image(webui, variable_storage, "web_img", (30, 50))
        decoded = util.decode_image(img)
        assert decoded.shape == (50, 30, 3)
        # Rotated clockwise: the blue half (left) is now the top
        assert decoded[5, 15, 0] > 200 and decoded[45, 15, 0] < 50
        assert bytes(img.data[:4]) == b"\x89PNG"
        assert "kind:image" in variable_storage.getf_variable_info("globals", "web_img").tags

        # Save as New, as JPEG
        _edit_global(webui, "web_img")
        modal = _image_editor(webui)
        _run_editor(webui, "e => e.flipX()")
        modal.locator("select.pyri-image-editor-format").select_option("jpeg")
        modal.locator(".pyri-image-editor-save-new").click()
        answer_picker(webui, "web_img_new", listed=False)
        alert = _dialog(webui, "alert")
        expect(alert.locator(".pyri-dialog-message")).to_contain_text('Image "web_img_new" saved')
        alert.locator(".pyri-dialog-ok").click()
        expect(modal).to_be_hidden(timeout=30000)
        new = _wait_for_image(webui, variable_storage, "web_img_new", (30, 50))
        assert bytes(new.data[:3]) == b"\xff\xd8\xff"
        assert "kind:image" in variable_storage.getf_variable_info("globals", "web_img_new").tags
        # The original is unchanged
        assert _stored_image(variable_storage, "web_img").data.tobytes() == img.data.tobytes()

        # Cancel with changes asks first
        _edit_global(webui, "web_img")
        modal = _image_editor(webui)
        _run_editor(webui, "e => e.flipY()")
        modal.locator(".pyri-image-editor-cancel").click()
        confirm = _dialog(webui, "confirm")
        expect(confirm.locator(".pyri-dialog-message")).to_contain_text("Discard the changes")
        confirm.locator(".pyri-dialog-ok").click()
        expect(modal).to_be_hidden(timeout=30000)
        assert _stored_image(variable_storage, "web_img").data.tobytes() == img.data.tobytes()

        # New Variable > Image, from a blank image
        form = _new_global(webui, "Image", "web_img_blank")
        form.locator(".pyri-dialog-field-source select").select_option("blank")
        form.locator(".pyri-dialog-field-width input").fill("64")
        form.locator(".pyri-dialog-field-height input").fill("48")
        form.locator(".pyri-dialog-ok").click()
        modal = _image_editor(webui)
        expect(modal.locator(".modal-title")).to_contain_text('New Image "web_img_blank"')
        expect(modal.locator(".pyri-image-editor-size")).to_have_text("64 × 48")
        _run_editor(
            webui,
            "e => e.addShape('rect', {fill: '#00ff00', stroke: '#00ff00', strokeWidth: 0, width: 20, height: 20,"
            " left: 32, top: 24, isRegular: true})",
        )
        modal.locator(".pyri-image-editor-save").click()
        expect(modal).to_be_hidden(timeout=30000)
        blank = _wait_for_image(webui, variable_storage, "web_img_blank", (64, 48))
        decoded = util.decode_image(blank)
        assert tuple(decoded[2, 2]) == (255, 255, 255)
        assert decoded[24, 32, 1] > 200 and decoded[24, 32, 2] < 50
        info = variable_storage.getf_variable_info("globals", "web_img_blank")
        assert "kind:image" in info.tags

        # Export as a PNG file
        expect(exact_cell(webui, "web_img")).to_have_count(1, timeout=30000)
        _select_global(webui, "web_img")
        visible_button(webui, "Export").click()
        dialog = _form(webui)
        dialog.locator(".pyri-dialog-field-format select").select_option("png")
        dialog.locator(".pyri-dialog-field-filename input").fill("web_img.png")
        with webui.expect_download(timeout=60000) as d:
            dialog.locator(".pyri-dialog-ok").click()
        path = tmp_path / "web_img.png"
        d.value.save_as(path)
        assert path.read_bytes() == img.data.tobytes()
    finally:
        for n in names:
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass


def test_no_console_tracebacks(webui):
    """No Python tracebacks were printed to the browser console by the tests above (the WebUI prints the exceptions
    it catches)"""
    tracebacks = [m for m in webui.console_messages if "Traceback (most recent call last)" in m]
    assert tracebacks == [], f"{len(tracebacks)} tracebacks in the browser console: see browser_console_test_webui.txt"


def test_globals_git(webui, variable_storage, pyri_logs, tmp_path):
    """Globals → Git: Settings (a remote), Snapshot (commit and push), History, and Import from a commit, of only the
    checked entries. A bare repository in the test's temporary directory is the git server"""
    import subprocess

    # A folder on the PyRI computer that doesn't exist yet: the first snapshot makes it a bare repository
    remote = tmp_path / "usb drive" / "webui_remote.git"
    names = ["web_git_a", "web_git_b"]
    for n in names:
        try:
            variable_storage.delete_variable("globals", n)
        except Exception:
            pass
    util.add_global(variable_storage, "web_git_a", "double", np.array([1.0]))
    util.add_global(variable_storage, "web_git_b", "double", np.array([2.0]))
    try:
        open_panel(webui, "Globals")
        expect(exact_cell(webui, "web_git_a")).to_have_count(1, timeout=30000)
        button = webui.locator(".pyri-globals-git:visible")
        expect(button).to_be_enabled(timeout=30000)
        button.click()
        dialog = webui.locator(".pyri-git-dialog")
        expect(dialog).to_be_visible(timeout=10000)

        # The dialog opens on Settings (no remote) or Snapshot (a remote from an earlier test)
        expect(dialog.locator(".pyri-git-message, .pyri-git-setting-remote_url")).to_be_visible(timeout=30000)
        # Settings
        dialog.locator(".pyri-git-tab-settings").click()
        url = dialog.locator(".pyri-git-setting-remote_url")
        expect(url).to_be_visible(timeout=10000)
        url.fill(str(remote))
        # Snapshot options: timestamps off by default; LFS can be chosen (git-lfs is installed)
        expect(dialog.locator(".pyri-git-setting-include_timestamps")).not_to_be_checked()
        expect(dialog.locator(".pyri-git-setting-lfs")).to_be_enabled()
        dialog.locator(".pyri-git-setting-branch").fill("main")
        dialog.locator(".pyri-git-setting-author_name").fill("WebUI Test")
        dialog.locator(".pyri-git-setting-token").fill("not-a-real-token")
        dialog.locator(".pyri-git-save-settings").scroll_into_view_if_needed()
        webui.screenshot(path=str(pyri_logs / "git_dialog_settings.png"))
        dialog.locator(".pyri-git-save-settings").click()
        status = dialog.locator(".pyri-git-status")
        expect(status).to_have_text("Saved", timeout=30000)
        # The token is write-only
        expect(dialog.locator(".pyri-git-setting-token")).to_have_value("")
        expect(dialog).to_contain_text("A token is set")
        saved = variable_storage.get_git().getf_settings()
        assert saved.has_token and saved.remote_url == str(remote) and saved.author_name == "WebUI Test"
        dialog.locator(".pyri-git-clear-token").click()
        expect(status).to_have_text("The token was removed", timeout=30000)

        # Snapshot
        dialog.locator(".pyri-git-tab-snapshot").click()
        expect(dialog.locator(".pyri-git-where")).to_contain_text(str(remote))
        # The default message is a placeholder: the box starts empty
        expect(dialog.locator(".pyri-git-message")).to_have_value("")
        expect(dialog.locator(".pyri-git-message")).to_have_attribute("placeholder", "PyRI database snapshot")
        dialog.locator(".pyri-git-message").fill("WebUI snapshot")
        expect(dialog.locator(".pyri-git-push")).to_be_checked()
        dialog.locator(".pyri-git-snapshot").click()
        expect(status).to_contain_text("Committed", timeout=120000)
        expect(status).to_contain_text("pushed")
        webui.screenshot(path=str(pyri_logs / "git_dialog_snapshot.png"))
        log = subprocess.run(
            ["git", "--git-dir", str(remote), "log", "-1", "--format=%s|%an", "main"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert log == "WebUI snapshot|WebUI Test"

        # Change both variables, then import only one of them from the snapshot
        variable_storage.setf_variable_value("globals", "web_git_a", util.RR.VarValue(np.array([10.0]), "double"))
        variable_storage.setf_variable_value("globals", "web_git_b", util.RR.VarValue(np.array([20.0]), "double"))
        dialog.locator(".pyri-git-tab-history").click()
        commit = dialog.locator(".pyri-git-commit", has_text="WebUI snapshot").first
        expect(commit).to_be_visible(timeout=60000)
        commit.locator(".pyri-git-import").click()
        entry_a = dialog.locator('.pyri-git-entry-check[data-path="variables/globals/web_git_a.meta.json"]')
        entry_b = dialog.locator('.pyri-git-entry-check[data-path="variables/globals/web_git_b.meta.json"]')
        expect(entry_a).to_be_checked(timeout=120000)
        expect(entry_b).to_be_checked()
        expect(dialog.locator(".pyri-git-plan")).to_contain_text("changed: value")
        webui.screenshot(path=str(pyri_logs / "git_dialog_import.png"))
        # Only web_git_a
        for i in range(dialog.locator(".pyri-git-group-check:enabled").count()):
            dialog.locator(".pyri-git-group-check:enabled").nth(i).uncheck()
        entry_a.check()
        dialog.locator(".pyri-git-do-import").click()
        confirm = webui.locator(".pyri-dialog-confirm")
        expect(confirm).to_contain_text("Import 1 entry")
        confirm.locator(".pyri-dialog-ok").click()
        expect(status).to_contain_text("Imported: 1 changed", timeout=120000)
        assert variable_storage.getf_variable_value("globals", "web_git_a").data[0] == 1.0
        assert variable_storage.getf_variable_value("globals", "web_git_b").data[0] == 20.0
        dialog.locator(".pyri-git-close").click()
        expect(dialog).to_have_count(0)
    finally:
        for n in names:
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass
