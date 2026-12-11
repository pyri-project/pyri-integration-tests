"""A plugin developer's debugger (debugpy, VS Code's Python debugger) debugs sandbox plugins, and works next to the
PyRI debugger (the sandbox's debug object, which uses sys.monitoring).

A second sandbox runs under python -m debugpy --listen, with a small sandbox function plugin (an entry point in a
.dist-info folder on PYTHONPATH). A minimal DAP client (dap_client.py) attaches, as VS Code would, sets a breakpoint
in the plugin, and procedures run in that sandbox call the plugin."""

import os
import subprocess
import sys
import threading

import pytest
from RobotRaconteur.Client import RR

import pyri_test_util as util
from dap_client import DapClient
from test_execution_state import _StateReader

pytestmark = pytest.mark.skipif(
    sys.version_info < (3, 12), reason="On 3.11 the sandbox's settrace stop hook replaces debugpy's tracer during a run"
)

DEBUGPY_PORT = 5679
SANDBOX_PORT = 59913
SANDBOX_URL = f"rr+tcp://localhost:{SANDBOX_PORT}?service=sandbox"

PLUGIN_SRC = '''"""A sandbox function plugin for tests/test_plugin_debugpy.py"""
from pyri.plugins.sandbox_functions import PyriSandboxFunctionsPluginFactory


def it_debugpy_scale(x):
    scaled = x * 3
    return scaled  # @plugin_bp


class _Factory(PyriSandboxFunctionsPluginFactory):
    def get_plugin_name(self):
        return "pyri-it-debugpy-plugin"

    def get_sandbox_function_names(self):
        return ["it_debugpy_scale"]

    def get_sandbox_functions(self):
        return {"it_debugpy_scale": it_debugpy_scale}


def get_sandbox_functions_factory():
    return _Factory()
'''

PROCEDURE = "def it_debugpy_proc():\n    a = 7\n    r = it_debugpy_scale(a)\n    print(r)\n"


@pytest.fixture(scope="module")
def plugin_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("debugpy_plugin")
    (d / "pyri_it_debugpy_plugin.py").write_text(PLUGIN_SRC)
    info = d / "pyri_it_debugpy_plugin-0.1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: pyri-it-debugpy-plugin\nVersion: 0.1\n")
    (info / "entry_points.txt").write_text(
        "[pyri.plugins.sandbox_functions]\npyri-it-debugpy-plugin = pyri_it_debugpy_plugin:get_sandbox_functions_factory\n"
    )
    return d


@pytest.fixture(scope="module")
def debugpy_sandbox(pyri_core, pyri_env, pyri_logs, plugin_dir):
    """A sandbox under debugpy, with the plugin. Yields (DAP client, sandbox client, plugin file, breakpoint line)"""
    env = dict(pyri_env)
    # A device name of its own: the stack's sandbox holds the lock of pyri_sandbox's device identifier
    from importlib import resources

    info = resources.files("pyri.sandbox").joinpath("pyri_sandbox_default_info.yml").read_text()
    info_file = plugin_dir / "debugpy_sandbox_info.yml"
    info_file.write_text(info.replace("name: pyri_sandbox\n", "name: pyri_it_debugpy_sandbox\n", 1))
    env["PYTHONPATH"] = str(plugin_dir) + os.pathsep + env.get("PYTHONPATH", "")
    log_path = pyri_logs / "debugpy_sandbox.txt"
    log = open(log_path, "w")
    p = subprocess.Popen(
        [
            sys.executable, "-m", "debugpy", "--listen", f"127.0.0.1:{DEBUGPY_PORT}", "--wait-for-client",
            "-m", "pyri.sandbox",
            f"--robotraconteur-tcp-port={SANDBOX_PORT}", "--robotraconteur-nodename=pyri_it_debugpy_sandbox",
            f"--device-manager-url={util.DEVICE_MANAGER_URL}", f"--device-info-file={info_file}",
        ],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )  # fmt: skip
    plugin_file = str(plugin_dir / "pyri_it_debugpy_plugin.py")
    bp_line = next(i for i, line in enumerate(PLUGIN_SRC.splitlines(), 1) if line.endswith("# @plugin_bp"))
    dap = DapClient("127.0.0.1", DEBUGPY_PORT, timeout=60)
    try:
        dap.request(
            "initialize",
            {"clientID": "pyri-it", "adapterID": "debugpy", "pathFormat": "path", "linesStartAt1": True,
             "columnsStartAt1": True},
        )  # fmt: skip
        attach_seq = dap.send("attach", {"justMyCode": False})
        dap.event("initialized")
        bps = dap.request("setBreakpoints", {"source": {"path": plugin_file}, "breakpoints": [{"line": bp_line}]})
        assert [b.get("verified") for b in bps["breakpoints"]] == [True], bps
        dap.request("configurationDone")
        dap.wait(lambda m: m.get("type") == "response" and m.get("request_seq") == attach_seq, 30)
        sandbox = util.wait_connect(SANDBOX_URL, timeout=90, process=p, log_path=log_path)
        yield dap, sandbox, plugin_file, bp_line
    finally:
        try:
            dap.request("disconnect", {"terminateDebuggee": False}, timeout=5)
        except Exception:
            pass
        dap.close()
        p.terminate()
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()
        log.close()


def _run_in_thread(sandbox, name):
    result = {}

    def run():
        try:
            result["res"] = util.run_procedure(sandbox, name, timeout=120)
        except Exception as e:
            result["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def _wait_plugin_stop(dap, plugin_file, bp_line):
    """Wait for debugpy's stop at the plugin breakpoint; returns the plugin frame's locals {name: value}"""
    m = dap.wait(lambda m: m.get("type") == "event" and m.get("event") in ("stopped", "terminated", "exited"), 60)
    assert m["event"] == "stopped", m
    assert m["body"]["reason"] == "breakpoint", m
    st = dap.request("stackTrace", {"threadId": m["body"]["threadId"]})
    top = st["stackFrames"][0]
    assert os.path.samefile(top["source"]["path"], plugin_file), top
    assert top["line"] == bp_line
    # The procedure's frame is below the plugin's
    assert any(f["name"] == "it_debugpy_proc" for f in st["stackFrames"]), [f["name"] for f in st["stackFrames"]]
    scopes = dap.request("scopes", {"frameId": top["id"]})["scopes"]
    variables = dap.request("variables", {"variablesReference": scopes[0]["variablesReference"]})["variables"]
    return m["body"]["threadId"], {v["name"]: v["value"] for v in variables}


def test_debugpy_breakpoint_in_a_plugin(variable_storage, debugpy_sandbox):
    dap, sandbox, plugin_file, bp_line = debugpy_sandbox
    util.add_procedure(variable_storage, "it_debugpy_proc", PROCEDURE, "pyri")
    t, result = _run_in_thread(sandbox, "it_debugpy_proc")
    thread_id, local_vars = _wait_plugin_stop(dap, plugin_file, bp_line)
    assert local_vars["x"] == "7"
    assert local_vars["scaled"] == "21"
    dap.request("continue", {"threadId": thread_id})
    t.join(60)
    assert "error" not in result, result
    assert list(result["res"].printed) == ["21"]


def test_debugpy_and_the_pyri_debugger_together(variable_storage, debugpy_sandbox):
    """A PyRI breakpoint in the procedure pauses first; after the PyRI resume, debugpy's plugin breakpoint hits"""
    dap, sandbox, plugin_file, bp_line = debugpy_sandbox
    util.add_procedure(variable_storage, "it_debugpy_proc", PROCEDURE, "pyri")
    debug = sandbox.get_debug()
    reader = _StateReader(sandbox)
    try:
        assert list(debug.setf_breakpoints("it-debugpy", "procedure", "it_debugpy_proc", [3], [])) == [3]
        t, result = _run_in_thread(sandbox, "it_debugpy_proc")
        s = reader.wait(lambda s: s["run_state"] == "paused" and s["pause_reason"] == "breakpoint", message="paused")
        assert s["frames"][-1][:4] == ("procedure", "it_debugpy_proc", "it_debugpy_proc", 3)
        a = [v for v in debug.getf_frame_variables(s["pause_id"], 0, "locals") if v.name == "a"]
        assert a and a[0].value == "7"
        # From a thread: when debugpy stops at the plugin breakpoint it suspends all the sandbox's threads, which can
        # catch the one still returning from resume(), so resume() may not return until debugpy continues
        resumed = {}

        def resume():
            try:
                resumed["res"] = debug.resume()
            except Exception as e:
                resumed["error"] = e

        resume_thread = threading.Thread(target=resume, daemon=True)
        resume_thread.start()
        thread_id, local_vars = _wait_plugin_stop(dap, plugin_file, bp_line)
        assert local_vars["scaled"] == "21"
        dap.request("continue", {"threadId": thread_id})
        resume_thread.join(60)
        assert "res" in resumed, resumed or "resume() did not return after debugpy continued"
        t.join(60)
        assert "error" not in result, result
        assert list(result["res"].printed) == ["21"]
    finally:
        try:
            debug.clear_breakpoints("it-debugpy")
        except RR.RobotRaconteurException:
            pass
        reader.close()
