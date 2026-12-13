"""The sandbox's execution state (getf_execution_state): the running procedure's lines, user module frames and Blockly
blocks, as the WebUI and VS Code editors highlight them"""

import sys
import threading
import time

import pytest
from RobotRaconteur.Client import RRN

import pyri_test_util as util

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="Execution frames need Python 3.12+")

UM_EXEC = """from pyri.user_module import sandbox_function
from pyri.sandbox_functions.sandbox_functions import time_wait


@sandbox_function
def um_exec_wait(seconds):
    x = seconds
    time_wait(x)
"""


class _StateReader:
    """Reads getf_execution_state in a thread, keeping each state"""

    def __init__(self, sandbox):
        self._names = {v: k for k, v in RRN.GetConstants("tech.pyri.sandbox", sandbox)["ProcedureRunStateCode"].items()}
        self._gen = sandbox.getf_execution_state()
        self.states = []
        self._closed = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._closed:
            try:
                s = self._gen.Next()
            except Exception:
                return
            frames = [
                (f.source_type, f.source_name, f.function_name, f.line_number, list(f.block_ids or []))
                for f in (s.frames or [])
            ]
            self.states.append(
                {
                    "seqno": s.seqno,
                    "run_state": self._names[s.run_state],
                    "procedure_name": s.procedure_name,
                    "frames": frames,
                    "error_message": s.error_message,
                    "pause_reason": s.pause_reason,
                    "pause_id": s.pause_id,
                    "debug_supported": s.debug_supported,
                }
            )

    def wait(self, fn, timeout=20, message="execution state"):
        return util.wait_for(lambda: next((s for s in reversed(self.states) if fn(s)), None), timeout, message)

    def close(self):
        self._closed = True
        try:
            self._gen.Close()
        except Exception:
            pass
        self._thread.join(15)


@pytest.fixture
def reader(sandbox):
    r = _StateReader(sandbox)
    yield r
    r.close()


def _run_in_thread(sandbox, name):
    result = {}

    def run():
        try:
            result["res"] = util.run_procedure(sandbox, name, timeout=60)
        except Exception as e:
            result["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def test_python_procedure_and_user_module_frames(variable_storage, sandbox, reader):
    util.add_user_module(variable_storage, "um_exec", UM_EXEC)
    util.add_procedure(
        variable_storage, "test_exec_py", 'def test_exec_py():\n    print("a")\n    um_exec_wait(3)\n', "pyri"
    )
    try:
        t, result = _run_in_thread(sandbox, "test_exec_py")
        s = reader.wait(lambda s: s["run_state"] == "running" and len(s["frames"]) == 2, message="nested frames")
        assert s["procedure_name"] == "test_exec_py"
        assert s["frames"] == [
            ("procedure", "test_exec_py", "test_exec_py", 3, []),
            ("user_module", "um_exec", "um_exec_wait", 8, []),
        ]
        t.join(30)
        assert "error" not in result, result
        s = reader.wait(lambda s: s["run_state"] == "completed", message="completed")
        assert s["frames"] == []
    finally:
        variable_storage.delete_variable("user_module", "um_exec")


def test_blockly_block_ids(variable_storage, sandbox, reader):
    util.add_procedure(
        variable_storage,
        "test_exec_blockly",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_exec_blockly"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "controls_repeat_ext",
                                    "id": "repeat",
                                    "inputs": {
                                        "TIMES": {"shadow": {"type": "math_number", "fields": {"NUM": 1}}},
                                        "DO": {
                                            "block": {"type": "time_wait", "id": "wait", "fields": {"WAIT_TIME": 3}}
                                        },
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        },
        "blockly",
    )
    t, result = _run_in_thread(sandbox, "test_exec_blockly")
    s = reader.wait(
        lambda s: s["run_state"] == "running" and s["frames"] and s["frames"][-1][4][-1:] == ["wait"],
        message="the wait block",
    )
    # A loop's markers also run in its body (Blockly's loop trap): the wait block is the current one
    assert "proc" not in s["frames"][-1][4]
    assert s["frames"][-1][1] == "test_exec_blockly"
    t.join(30)
    assert "error" not in result, result


def test_error_keeps_frames(variable_storage, sandbox, reader):
    util.add_procedure(
        variable_storage,
        "test_exec_error",
        'def test_exec_error():\n    x = 1\n    raise ValueError("exec boom")\n',
        "pyri",
    )
    with pytest.raises(Exception, match="exec boom"):
        util.run_procedure(sandbox, "test_exec_error")
    s = reader.wait(lambda s: s["run_state"] == "error" and s["procedure_name"] == "test_exec_error", message="error")
    assert s["frames"][-1][:4] == ("procedure", "test_exec_error", "test_exec_error", 3)
    assert "exec boom" in s["error_message"]


def test_stop_keeps_frames(variable_storage, sandbox, reader):
    util.add_procedure(
        variable_storage,
        "test_exec_stop",
        "def test_exec_stop():\n    n = 0\n    while True:\n        n = n + 1\n",
        "pyri",
    )
    t, result = _run_in_thread(sandbox, "test_exec_stop")
    reader.wait(lambda s: s["run_state"] == "running" and s["procedure_name"] == "test_exec_stop", message="running")
    time.sleep(0.5)
    sandbox.stop_all()
    t.join(15)
    assert not t.is_alive()
    s = reader.wait(lambda s: s["run_state"] == "stopped", message="stopped")
    assert s["frames"][-1][1] == "test_exec_stop"
    assert s["frames"][-1][3] in (3, 4)


def test_stop_during_time_wait(variable_storage, sandbox, reader):
    """Stop wakes time_wait at once, and the run ends stopped"""
    util.add_procedure(
        variable_storage,
        "test_exec_stop_wait",
        "def test_exec_stop_wait():\n    time_wait(30)\n    print('after')\n",
        "pyri",
    )
    t, result = _run_in_thread(sandbox, "test_exec_stop_wait")
    reader.wait(
        lambda s: s["run_state"] == "running" and s["procedure_name"] == "test_exec_stop_wait", message="running"
    )
    time.sleep(0.5)
    t0 = time.monotonic()
    sandbox.stop_all()
    t.join(15)
    assert not t.is_alive()
    assert time.monotonic() - t0 < 2.5
    s = reader.wait(
        lambda s: s["run_state"] == "stopped" and s["procedure_name"] == "test_exec_stop_wait", message="stopped"
    )
    assert s["frames"][-1][1:4] == ("test_exec_stop_wait", "test_exec_stop_wait", 2)
