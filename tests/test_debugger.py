"""The sandbox's debug object (sandbox.debug), through Robot Raconteur as the VS Code adapter and the WebUI use it:
breakpoints in procedures and user modules, stepping, pause, variables, and program master's paused flag"""

import sys
import threading
import time

import pytest
from RobotRaconteur.Client import RR, RRN

import pyri_test_util as util
from pyri.util.variable_storage import new_variable_definition
from test_execution_state import _StateReader

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="Debugging needs Python 3.12+")

CLIENT = "integration-test"

UM_DBG = """from pyri.user_module import sandbox_function


@sandbox_function
def um_dbg_double(value):
    doubled = value * 2
    return doubled
"""


@pytest.fixture
def reader(sandbox):
    r = _StateReader(sandbox)
    yield r
    r.close()


@pytest.fixture
def debug(sandbox):
    d = sandbox.get_debug()
    yield d
    try:
        d.clear_breakpoints(CLIENT)
        d.setf_exception_breakpoints(CLIENT, [])
    except Exception:
        pass
    # A failed test may leave its run paused
    sandbox.stop_all()


def _run_in_thread(fn):
    result = {}

    def run():
        try:
            gen = fn()
            try:
                while True:
                    result["res"] = gen.Next()
            except RR.StopIterationException:
                pass
        except Exception as e:
            result["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def _paused(reader, name, reason=None, after=0):
    return reader.wait(
        lambda s: (
            s["run_state"] == "paused"
            and s["procedure_name"] == name
            and s["pause_id"] > after
            and (reason is None or s["pause_reason"] == reason)
        ),
        message=f"{name} paused ({reason})",
    )


def _variables(debug, state, frame_index, path="locals"):
    return {
        v.display_name: (v.type_name, v.value, v.expandable, v.path)
        for v in debug.getf_frame_variables(state["pause_id"], frame_index, path)
    }


def test_debug_supported(reader):
    s = reader.wait(lambda s: True)
    assert s["debug_supported"] is True


def test_user_module_breakpoint_variables_and_resume(variable_storage, sandbox, debug, reader):
    util.add_user_module(variable_storage, "um_dbg", UM_DBG)
    util.add_procedure(
        variable_storage,
        "test_dbg_py",
        "def test_dbg_py():\n    data = [1, 2, 3]\n    r = um_dbg_double(21)\n    print(r)\n",
        "pyri",
    )
    try:
        # Line 7 (return doubled) has code; line 2 (blank) has none
        verified = debug.setf_breakpoints(CLIENT, "user_module", "um_dbg", [3, 7], [])
        assert list(verified) == [7]
        t, result = _run_in_thread(lambda: sandbox.execute_procedure("test_dbg_py", []))
        s = _paused(reader, "test_dbg_py", "breakpoint")
        assert [f[:4] for f in s["frames"]] == [
            ("procedure", "test_dbg_py", "test_dbg_py", 3),
            ("user_module", "um_dbg", "um_dbg_double", 7),
        ]
        module_vars = _variables(debug, s, 1)
        assert module_vars["value"][:2] == ("int", "21")
        assert module_vars["doubled"][:2] == ("int", "42")
        proc_vars = _variables(debug, s, 0)
        assert proc_vars["data"][:3] == ("list", "[1, 2, 3]", True)
        items = debug.getf_frame_variables(s["pause_id"], 0, proc_vars["data"][3])
        assert [v.value for v in items] == ["1", "2", "3"]
        # Step out stops at the caller's next line (the rest of line 3 starts no new line)
        debug.step(RRN.GetConstants("tech.pyri.sandbox", sandbox)["DebugStepKind"]["out"])
        s2 = _paused(reader, "test_dbg_py", "step", s["pause_id"])
        assert [f[:4] for f in s2["frames"]] == [("procedure", "test_dbg_py", "test_dbg_py", 4)]
        assert _variables(debug, s2, 0)["r"][:2] == ("int", "42")
        # An old pause's frames are gone
        with pytest.raises(RR.RobotRaconteurException):
            debug.getf_frame_variables(s["pause_id"], 0, "locals")
        debug.resume()
        t.join(30)
        assert "error" not in result, result
        assert list(result["res"].printed) == ["42"]
    finally:
        variable_storage.delete_variable("user_module", "um_dbg")


def test_clear_breakpoints_runs_through(variable_storage, sandbox, debug, reader):
    util.add_procedure(variable_storage, "test_dbg_clear", "def test_dbg_clear():\n    x = 1\n    print(x)\n", "pyri")
    assert list(debug.setf_breakpoints(CLIENT, "procedure", "test_dbg_clear", [2], [])) == [2]
    debug.clear_breakpoints(CLIENT)
    res = util.run_procedure(sandbox, "test_dbg_clear", timeout=30)
    assert list(res.printed) == ["1"]


def test_stepping_blockly_uses_blockly_names(variable_storage, sandbox, debug, reader):
    util.add_procedure(
        variable_storage,
        "test_dbg_blockly",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_dbg_blockly"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "variables_set",
                                    "id": "set",
                                    "fields": {"VAR": {"id": "v1"}},
                                    "inputs": {
                                        "VALUE": {"block": {"type": "math_number", "fields": {"NUM": 5}}},
                                    },
                                    "next": {
                                        "block": {
                                            "type": "variables_set",
                                            "id": "set2",
                                            "fields": {"VAR": {"id": "v2"}},
                                            "inputs": {
                                                "VALUE": {"block": {"type": "math_number", "fields": {"NUM": 7}}},
                                            },
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            },
            "variables": [{"name": "my var", "id": "v1"}, {"name": "print", "id": "v2"}],
        },
        "blockly",
    )
    over = RRN.GetConstants("tech.pyri.sandbox", sandbox)["DebugStepKind"]["over"]
    t, result = _run_in_thread(lambda: debug.execute_procedure_stepping("test_dbg_blockly", []))
    # The entry pause is on the procedure's block, before its first statement
    s = _paused(reader, "test_dbg_blockly", "entry")
    assert s["frames"][-1][4][-1:] == ["proc"]
    debug.step(over)
    s = _paused(reader, "test_dbg_blockly", "step", s["pause_id"])
    assert s["frames"][-1][4][-1:] == ["set"]
    debug.step(over)
    s = _paused(reader, "test_dbg_blockly", "step", s["pause_id"])
    assert s["frames"][-1][4][-1:] == ["set2"]
    v = _variables(debug, s, 0)
    # By their Blockly names ("my var" is my_var in Python, "print" is print2), and no generator helpers
    assert v["my var"][:2] == ("int", "5")
    assert set(v) <= {"my var", "print"}
    debug.resume()
    t.join(30)
    assert "error" not in result, result


def test_pause_running_then_stop(variable_storage, sandbox, debug, reader):
    util.add_procedure(
        variable_storage,
        "test_dbg_loop",
        "def test_dbg_loop():\n    n = 0\n    while True:\n        n = n + 1\n        time_wait(0.01)\n",
        "pyri",
    )
    t, result = _run_in_thread(lambda: sandbox.execute_procedure("test_dbg_loop", []))
    reader.wait(lambda s: s["run_state"] == "running" and s["procedure_name"] == "test_dbg_loop", message="running")
    debug.pause()
    s = _paused(reader, "test_dbg_loop", "pause")
    assert int(_variables(debug, s, 0)["n"][1]) >= 0
    sandbox.stop_all()
    t.join(15)
    assert not t.is_alive()
    reader.wait(lambda s: s["run_state"] == "stopped", message="stopped")


def test_resume_when_not_paused_is_refused(debug):
    with pytest.raises(RR.InvalidOperationException):
        debug.resume()


def test_program_master_shows_paused(variable_storage, sandbox, program_master, debug, reader):
    util.add_procedure(
        variable_storage, "program_dbg_step", "def program_dbg_step():\n    x = 1\n    print(x)\n", "pyri"
    )
    program = util.make_program(program_master, [("dbg", "program_dbg_step")])
    persistence, protection = util._var_consts(variable_storage)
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
    debug.setf_breakpoints(CLIENT, "procedure", "program_dbg_step", [3], [])

    def paused_flag():
        ext = program_master.program_state.PeekInValue()[0].extended or {}
        if "procedure_paused" not in ext:
            return None
        return bool(ext["procedure_paused"].data[0]), str(ext["procedure_pause_reason"].data)

    try:
        program_master.load_program("main")
        program_master.clear_step_pointer()
        program_master.run()
        _paused(reader, "program_dbg_step", "breakpoint")
        assert util.wait_for(lambda: paused_flag() == (True, "breakpoint") or None, 15, "program master paused flag")
        debug.clear_breakpoints(CLIENT)
        debug.resume()
        util.wait_for(lambda: paused_flag() == (False, "") or None, 15, "program master paused flag cleared")
    finally:
        try:
            program_master.stop()
        except Exception:
            pass
        time.sleep(1)
