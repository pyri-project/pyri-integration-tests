"""pyri-run: procedures and user modules from a folder, run as plain Python against the running services and the
simulator's robot"""

import os
import signal
import subprocess
import sys
import textwrap
import time

import numpy as np
import pytest

import pyri_test_util as util
from dap_client import DapClient
from test_services import _sim_joint_position

MODULE = """
from pyri.user_module import procedure, sandbox_function


@sandbox_function
def runmod_target():
    return [12.0, -75.0, 75.0, -90.0, -85.0, 20.0]


@procedure
def report(label: str = "done"):
    total = 0
    for i in range(3):
        total += i  # @module_bp
    print(f"report {label} {total}")
"""

RUN_MOVE = """
def run_move():
    robot_movej(geometry_degrees_to_radians(runmod_target()), 100, True)
    print(geometry_radians_to_degrees(robot_get_joint_position()))
    runmod.report("moved")
"""

SLOW_TARGET = [-50.0, -100.0, 60.0, -40.0, -40.0, -50.0]

RUN_SLOW = f"""
def run_slow():
    robot_movej(geometry_degrees_to_radians({SLOW_TARGET!r}), 5, True)
    print("arrived")
"""

USES_STORED = """
def run_uses_stored():
    run_stored_helper()
    print("after stored")
"""

BP_PROC = """
def run_bp():
    a = 7
    b = a * 6  # @proc_bp
    print(b)
    runmod.report("bp")
"""


@pytest.fixture(scope="module")
def run_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("pyri_run")
    files = {
        "user_modules/runmod.py": MODULE,
        "procedures/run_move.py": RUN_MOVE,
        "procedures/run_slow.py": RUN_SLOW,
        "procedures/run_uses_stored.py": USES_STORED,
        "procedures/run_bp.py": BP_PROC,
    }
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text))
    return root


def pyri_run(*args, timeout=180):
    p = subprocess.run(
        [util.console_script("pyri-run"), "--device-manager-url", util.DEVICE_MANAGER_URL, "--allow-motion", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


@pytest.mark.parametrize("restricted", [False, True])
def test_pyri_run_moves_robot(sim_devices, mini_sim, run_root, restricted):
    """A folder procedure moves the simulator's robot through the robotics service, with a sandbox function and a
    procedure of a folder user module"""
    extra = ["--restricted"] if restricted else []
    code, out, err = pyri_run("-p", str(run_root), *extra, "run_move")
    assert code == 0, err
    target = [12.0, -75.0, 75.0, -90.0, -85.0, 20.0]
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)
    lines = out.splitlines()
    assert lines[-1] == "report moved 3"
    assert 'Procedure "run_move" complete: SUCCESS' in err


def test_pyri_run_interrupt_stops_robot(sim_devices, mini_sim, run_root):
    """Ctrl+C during a motion stops the robot, and pyri-run exits with 130"""
    start = _sim_joint_position(mini_sim)
    p = subprocess.Popen(
        [util.console_script("pyri-run"), "--device-manager-url", util.DEVICE_MANAGER_URL, "--allow-motion", "-p", str(run_root),
         "run_slow"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        util.wait_for(
            lambda: np.max(np.abs(_sim_joint_position(mini_sim) - start)) > 1.0, 60, "robot moving", interval=0.05
        )
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=60)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 130, err
    assert "arrived" not in out
    # Stopped partway, and not moving
    time.sleep(1.0)
    a = _sim_joint_position(mini_sim)
    time.sleep(1.0)
    b = _sim_joint_position(mini_sim)
    np.testing.assert_allclose(a, b, atol=0.2)
    assert np.max(np.abs(b - SLOW_TARGET)) > 5


def test_pyri_run_with_stored(sim_devices, variable_storage, run_root):
    """--with-stored falls back to the stored procedures for names the folder doesn't have"""
    util.add_procedure(
        variable_storage, "run_stored_helper", 'def run_stored_helper():\n    print("stored helper")\n', "pyri"
    )
    code, out, err = pyri_run("-p", str(run_root), "run_uses_stored")
    assert code == 1
    assert "run_stored_helper" in err

    code, out, err = pyri_run("-p", str(run_root), "--with-stored", "run_uses_stored")
    assert code == 0, err
    assert out.splitlines() == ["stored helper", "after stored"]


def _line(src, marker):
    return next(i for i, line in enumerate(textwrap.dedent(src).splitlines(), 1) if line.endswith(marker))


@pytest.mark.parametrize("restricted", [False, True])
def test_pyri_run_debugpy(run_root, pyri_logs, restricted):
    """debugpy (VS Code's Python debugger) stops at breakpoints in a folder procedure and a folder user module"""
    port = 5681 if restricted else 5680
    proc_file = str(run_root / "procedures" / "run_bp.py")
    module_file = str(run_root / "user_modules" / "runmod.py")
    log_path = pyri_logs / f"pyri_run_debugpy_{port}.txt"
    log = open(log_path, "w")
    p = subprocess.Popen(
        [sys.executable, "-m", "debugpy", "--listen", f"127.0.0.1:{port}", "--wait-for-client",
         "-m", "pyri.sandbox.local_run", "--no-devices", "-p", str(run_root),
         *(["--restricted"] if restricted else []), "run_bp"],
        stdout=log, stderr=subprocess.STDOUT,
    )  # fmt: skip
    dap = DapClient("127.0.0.1", port, timeout=60)
    try:
        dap.request(
            "initialize",
            {"clientID": "pyri-it", "adapterID": "debugpy", "pathFormat": "path", "linesStartAt1": True,
             "columnsStartAt1": True},
        )  # fmt: skip
        attach_seq = dap.send("attach", {"justMyCode": False})
        dap.event("initialized")
        for path, line in ((proc_file, _line(BP_PROC, "# @proc_bp")), (module_file, _line(MODULE, "# @module_bp"))):
            bps = dap.request("setBreakpoints", {"source": {"path": path}, "breakpoints": [{"line": line}]})
            assert [b.get("verified") for b in bps["breakpoints"]] == [True], bps
        dap.request("configurationDone")
        dap.wait(lambda m: m.get("type") == "response" and m.get("request_seq") == attach_seq, 30)

        def stop():
            m = dap.wait(lambda m: m.get("type") == "event" and m.get("event") in ("stopped", "terminated"), 90)
            assert m["event"] == "stopped", m
            st = dap.request("stackTrace", {"threadId": m["body"]["threadId"]})
            top = st["stackFrames"][0]
            scopes = dap.request("scopes", {"frameId": top["id"]})["scopes"]
            variables = dap.request("variables", {"variablesReference": scopes[0]["variablesReference"]})
            return m["body"]["threadId"], top, {v["name"]: v["value"] for v in variables["variables"]}

        thread, top, local_vars = stop()
        assert os.path.samefile(top["source"]["path"], proc_file), top
        assert top["line"] == _line(BP_PROC, "# @proc_bp")
        assert local_vars.get("a") == "7"
        dap.request("continue", {"threadId": thread})

        thread, top, local_vars = stop()
        assert os.path.samefile(top["source"]["path"], module_file), top
        assert local_vars.get("label") == "'bp'"
        dap.request("setBreakpoints", {"source": {"path": module_file}, "breakpoints": []})
        dap.request("continue", {"threadId": thread})
        assert p.wait(60) == 0
    finally:
        dap.close()
        if p.poll() is None:
            p.kill()
            p.wait()
        log.close()
    text = log_path.read_text()
    assert "42" in text and "report bp 3" in text, text
