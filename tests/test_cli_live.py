"""pyri-cli's live commands (status, procedure, output, program, global, config, device, tool) against the running
services, as a script uses them: exit codes, --json, and the run being stopped on a timeout or Ctrl-C"""

import json
import signal
import subprocess

import numpy as np
import pytest

import pyri_test_util as util

OK_PROC = "def cli_live_ok(n):\n    print('ok ' + n)\n    proc_result_set('DONE')\n"
FAIL_PROC = "def cli_live_fail():\n    print('before')\n    raise ValueError('cli live failed')\n"
FOREVER_PROC = "def cli_live_forever():\n    while True:\n        print('looping')\n        time_wait(0.2)\n"
STEP_PROC = (
    'def cli_live_step(tag):\n    global_variable_set("cli_live_trace", global_variable_get("cli_live_trace") + tag)\n'
)
PROCEDURES = {
    "cli_live_ok": OK_PROC,
    "cli_live_fail": FAIL_PROC,
    "cli_live_forever": FOREVER_PROC,
    "cli_live_step": STEP_PROC,
}

MAIN_YAML = """\
steps:
  - name: first
    procedure: cli_live_step
    args: [a]
    next:
      - {result: DEFAULT, op: next}
  - name: second
    procedure: cli_live_step
    args: [b]
    next:
      - {result: DEFAULT, op: stop}
"""


def _cmd(args):
    return [util.console_script("pyri-cli"), *args, "--device-manager-url", util.DEVICE_MANAGER_URL]


def cli(*args, timeout=120):
    """Runs pyri-cli: (exit code, stdout, stderr)"""
    p = subprocess.run(_cmd(args), capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def cli_json(*args, timeout=120):
    code, out, err = cli(*args, "--json", timeout=timeout)
    assert code == 0, err
    return json.loads(out)


def _delete(variable_storage, device, names):
    for n in names:
        try:
            variable_storage.delete_variable(device, n)
        except Exception:
            pass


@pytest.fixture
def procedures(variable_storage):
    for name, src in PROCEDURES.items():
        _delete(variable_storage, "procedure", [name])
        util.add_procedure(variable_storage, name, src, "pyri")
    yield
    _delete(variable_storage, "procedure", PROCEDURES)


def test_cli_status(pyri_core):
    s = cli_json("status", "--wait", "60")
    assert s["reachable"] and s["ready"]
    assert set(s["services"]) == {"variable_storage", "devices_states", "sandbox", "program_master"}

    p = subprocess.run(
        [util.console_script("pyri-cli"), "status", "--device-manager-url", "rr+tcp://localhost:1?service=device_manager",
         "--connect-timeout", "1"],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert p.returncode == 3, p.stderr
    assert "not reachable" in p.stdout


def test_cli_procedure_run(pyri_core, procedures):
    # Refused without --allow-motion, before anything starts
    code, out, err = cli("procedure", "run", "cli_live_ok", "x")
    assert code == 2 and out == ""
    assert "--allow-motion" in err

    code, out, err = cli("procedure", "run", "cli_live_ok", "x", "--allow-motion")
    assert code == 0, err
    assert out == "ok x\n"
    assert "DONE" in err

    r = cli_json("procedure", "run", "cli_live_ok", "y", "--allow-motion")
    assert r["status"] == "success" and r["result_code"] == "DONE" and r["printed"] == ["ok y"]
    entries = cli_json("output", "--run", str(r["run_number"]))
    assert "ok y" in [e["text"] for e in entries]

    code, out, err = cli("procedure", "run", "cli_live_fail", "--allow-motion")
    assert code == 1
    assert out == "before\n"
    assert "cli live failed" in err

    # A timeout stops the run: exit 4
    code, out, err = cli("procedure", "run", "cli_live_forever", "--allow-motion", "--timeout", "2")
    assert code == 4, err
    code, out, err = cli("procedure", "list", "--json")
    names = [p["name"] for p in json.loads(out)]
    assert {"cli_live_ok", "cli_live_fail", "cli_live_forever"} <= set(names)


def test_cli_procedure_run_interrupted(pyri_core, procedures):
    """Ctrl-C stops the run and exits 130; --follow prints the output as it comes"""
    p = subprocess.Popen(
        _cmd(["procedure", "run", "cli_live_forever", "--allow-motion", "--follow"]),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert p.stdout.readline() == "looping\n"
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=60)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 130, err
    assert "was stopped" in err
    assert cli("procedure", "run", "cli_live_ok", "z", "--allow-motion")[0] == 0


def test_cli_program(pyri_core, procedures, variable_storage, program_master, tmp_path):
    util.add_global(variable_storage, "cli_live_trace", "string", "")
    _delete(variable_storage, "program", ["main"])
    f = tmp_path / "main.yaml"
    f.write_text(MAIN_YAML)
    try:
        code, out, err = cli("program", "import", str(f), "--dry-run")
        assert code == 0, err
        assert "Would be created" in out
        r = cli_json("program", "import", str(f))
        assert r["result"] == "created" and r["steps"] == 2

        exported = tmp_path / "exported.yaml"
        code, _, err = cli("program", "export", str(exported))
        assert code == 0, err
        assert cli_json("program", "import", str(exported))["result"] == "unchanged"

        code, _, err = cli("program", "run", "--wait")
        assert code == 2 and "--allow-motion" in err
        code, out, err = cli("program", "run", "--allow-motion", "--wait", "--timeout", "60")
        assert code == 0, err
        assert variable_storage.getf_variable_value("globals", "cli_live_trace").data == "ab"
        s = cli_json("program", "state")
        assert not s["running"]
    finally:
        _delete(variable_storage, "program", ["main"])
        _delete(variable_storage, "globals", ["cli_live_trace"])


def test_cli_global(pyri_core, variable_storage):
    _delete(variable_storage, "globals", ["cli_live_speed", "cli_live_vec"])
    try:
        code, _, err = cli("global", "set", "cli_live_speed", "0.5")
        assert code == 1, err
        code, out, err = cli("global", "set", "cli_live_speed", "0.5", "--create", "double")
        assert code == 0, err
        assert "Created" in out
        code, out, err = cli("global", "get", "cli_live_speed")
        assert code == 0 and float(out) == 0.5
        assert cli("global", "set", "cli_live_vec", "1, 2, 3", "--create", "double[]")[0] == 0
        assert cli_json("global", "get", "cli_live_vec")["value"] == [1.0, 2.0, 3.0]
        np.testing.assert_array_equal(variable_storage.getf_variable_value("globals", "cli_live_vec").data, [1, 2, 3])
        assert "cli_live_vec" in [g["name"] for g in cli_json("global", "list")]

        assert cli("global", "delete", "cli_live_speed", "cli_live_vec")[0] == 0
        code, _, err = cli("global", "get", "cli_live_speed")
        assert code == 1 and "cli_live_speed" in err
    finally:
        _delete(variable_storage, "globals", ["cli_live_speed", "cli_live_vec"])


def test_cli_config(pyri_core, variable_storage):
    variable_storage.add_configuration("cli_live_cfg", "integration test")
    try:
        assert "cli_live_cfg" in [c["name"] for c in cli_json("config", "list")]
        code, _, err = cli("config", "use", "cli_live_cfg")
        assert code == 0, err
        assert variable_storage.getf_current_configuration() == "cli_live_cfg"
        code, out, _ = cli("config", "current")
        assert out.strip() == "cli_live_cfg"
    finally:
        cli("config", "use", "default")
        variable_storage.delete_configuration("cli_live_cfg")
    assert variable_storage.getf_current_configuration() == "default"


def test_cli_devices_and_tool(sim_devices, mini_sim):
    devices = {d["nickname"]: d for d in cli_json("device", "list")}
    assert set(util.SIM_DEVICES) <= set(devices)
    assert devices["robot"]["status"] == "ready"

    tools = [t["name"] for t in cli_json("tool", "list", "--plugin", "robotics")]
    assert "robotics.get_robot_state" in tools
    r = cli_json("tool", "run", "robotics.get_robot_state")
    q_sim = np.asarray(mini_sim.robot_state.PeekInValue()[0].joint_position)
    np.testing.assert_allclose(r["result"]["joint_position_rad"], q_sim, atol=1e-3)
