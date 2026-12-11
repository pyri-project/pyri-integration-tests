"""User modules (proof of concept): Python files in variable storage that give procedures sandbox functions and
procedures, and procedures calling other procedures"""

import json
import threading
import time

import numpy as np
import pytest

import pyri_test_util as util


CELL_CONFIG = """
SLOT_JOINTS_DEG = {
    0: [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
    1: [12.0, -82.0, 82.0, -90.0, -80.0, 10.0],
}
"""

CELL_UTILS = """
import numpy as np
from pyri.user_module import sandbox_function, procedure, blockly_category
from pyri.sandbox_context import PyriSandboxContext
from pyri.sandbox_functions.sandbox_functions import proc_result_set
from pyri.robotics.sandbox_functions import robot_movej, robot_set_active_robot
from pyri_user_modules import um_cell_config

blockly_category("Cell", 120)


@sandbox_function(
    category="Cell",
    fields=("SLOT",),
    blockly={
        "type": "um_slot_joints",
        "message0": "joints for slot %1",
        "args0": [{"type": "field_number", "name": "SLOT", "value": 0, "min": 0}],
        "output": None,
        "colour": 120,
    },
)
def um_slot_joints(slot: int):
    \"\"\"The joint target of a tray slot, in radians\"\"\"
    return np.deg2rad(um_cell_config.SLOT_JOINTS_DEG[int(slot)]).tolist()


@sandbox_function
def um_add(a, b):
    return a + b


@procedure
def setup():
    robot_set_active_robot("robot")
    print("setup done")


@procedure
def goto_slot(slot: int):
    if slot not in um_cell_config.SLOT_JOINTS_DEG:
        proc_result_set("NO_SLOT")
        return
    robot_movej(um_slot_joints(slot), 100, True)
    print(f"at slot {slot}")


@procedure
def show_args(n: int, x: float, flag: bool, text: str):
    print(repr((n, x, flag, text)))
    proc_result_set("SHOWN")


@procedure
def fails():
    raise ValueError("module procedure failed")
"""


@pytest.fixture(scope="module")
def cell_modules(variable_storage):
    util.add_user_module(variable_storage, "um_cell_config", CELL_CONFIG)
    util.add_user_module(variable_storage, "um_cell_utils", CELL_UTILS)
    yield
    for n in ("um_cell_config", "um_cell_utils"):
        variable_storage.delete_variable("user_module", n)


def test_procedure_calls_module(cell_modules, variable_storage, sandbox):
    """A restricted procedure uses a module's sandbox functions (flat) and procedures (module.name), and reads the
    called procedure's result code"""
    util.add_procedure(
        variable_storage,
        "test_um_calls_module",
        "\n".join(
            [
                "def test_um_calls_module():",
                "    print(um_add(2, 3))",
                "    um_cell_utils.goto_slot(7)",
                "    print(proc_last_result_get())",
                "    um_cell_utils.show_args(1, 2.5, True, 'a')",
                "    print(proc_last_result_get())",
                "    print(proc_result_get())",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_um_calls_module")
    assert list(res.printed) == ["5", "NO_SLOT", "(1, 2.5, True, 'a')", "SHOWN", "None"]
    # The called procedures' results don't change the caller's
    assert res.result_code == "SUCCESS"


def test_run_module_procedure(cell_modules, sandbox):
    """execute_procedure runs a module procedure as module.name, converting the string arguments"""
    res = util.run_procedure(sandbox, "um_cell_utils.show_args", ["4", "0.5", "false", "x"])
    assert list(res.printed) == ["(4, 0.5, False, 'x')"]
    assert res.result_code == "SHOWN"

    with pytest.raises(Exception, match="no procedure"):
        util.run_procedure(sandbox, "um_cell_utils.nope")


def test_stored_procedures_call_each_other(variable_storage, sandbox):
    """Stored procedures call other stored procedures (PyRI and Blockly) by name, and helper functions in their own
    source"""
    util.add_procedure(
        variable_storage,
        "test_um_callee",
        "def test_um_callee(n):\n    print('callee ' + str(n))\n    proc_result_set('CALLEE_' + str(n))\n",
        "pyri",
    )
    util.add_procedure(
        variable_storage,
        "test_um_caller",
        "\n".join(
            [
                "def helper(n):",
                "    return n * 2",
                "def test_um_caller():",
                "    proc_result_set('CALLER')",
                "    test_um_callee(helper(21))",
                "    print(proc_last_result_get())",
                "    test_um_blockly_callee()",
                "    print(proc_last_result_get())",
            ]
        ),
        "pyri",
    )
    util.add_procedure(
        variable_storage,
        "test_um_blockly_callee",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_um_blockly_callee"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {"block": {"type": "text", "id": "t", "fields": {"TEXT": "blockly"}}}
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
    res = util.run_procedure(sandbox, "test_um_caller")
    assert list(res.printed) == ["callee 42", "CALLEE_42", "blockly", "SUCCESS"]
    assert res.result_code == "CALLER"


def test_blockly_uses_module_block(cell_modules, variable_storage, sandbox):
    """A Blockly procedure uses a block defined by a module's @sandbox_function"""
    util.add_procedure(
        variable_storage,
        "test_um_blockly_block",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_um_blockly_block"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {"block": {"type": "um_slot_joints", "id": "s", "fields": {"SLOT": 0}}}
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
    res = util.run_procedure(sandbox, "test_um_blockly_block")
    np.testing.assert_allclose(json.loads(res.printed[0]), np.deg2rad([0.0, -90.0, 90.0, -90.0, -90.0, 0.0]))


def _collect_output(sandbox, stop_text, timeout=60):
    """Collect the sandbox output in a thread until an output contains stop_text"""
    out = []
    gen = sandbox.getf_output()
    gen.Next()  # returns at once: the generator is attached, and gets all output from here on

    def run():
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            for o in gen.Next().output_list:
                out.append(o)
                if stop_text in o.output:
                    gen.Close()
                    return

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return out, t


def test_error_path_and_call_path(cell_modules, variable_storage, sandbox):
    """Output is labelled with the innermost procedure and its call path; errors name the procedure path"""
    util.add_procedure(
        variable_storage,
        "test_um_error",
        "def test_um_error():\n    um_cell_utils.show_args(1, 1.0, False, 'p')\n    um_cell_utils.fails()\n",
        "pyri",
    )
    out, t = _collect_output(sandbox, 'Execute procedure "test_um_error" failed')
    with pytest.raises(Exception, match="module procedure failed"):
        util.run_procedure(sandbox, "test_um_error")
    t.join(30)
    shown = [o for o in out if o.output == "(1, 1.0, False, 'p')"]
    assert shown and shown[0].procedure_name == "um_cell_utils.show_args"
    assert list(shown[0].call_path) == ["test_um_error", "um_cell_utils.show_args"]
    err = [o for o in out if "failed" in o.output][-1]
    assert "failed in test_um_error > um_cell_utils.fails" in err.output
    assert "<user_module um_cell_utils>" in err.output


def test_module_load_error_is_reported(variable_storage, sandbox):
    """A module that fails to load is reported, and procedures that don't use it still run"""
    util.add_user_module(variable_storage, "um_broken", "def broken(:\n")
    try:
        util.add_procedure(
            variable_storage, "test_um_unaffected", "def test_um_unaffected():\n    print('ok')\n", "pyri"
        )
        out, t = _collect_output(sandbox, 'Procedure "test_um_unaffected" complete')
        res = util.run_procedure(sandbox, "test_um_unaffected")
        t.join(30)
        assert list(res.printed) == ["ok"]
        assert any('User module "um_broken" failed to load' in o.output for o in out)
    finally:
        variable_storage.delete_variable("user_module", "um_broken")


def test_module_edit_applies_next_run(variable_storage, sandbox):
    """Modules load fresh for each run: an edit applies right away, and no state carries over"""
    src = (
        "from pyri.user_module import procedure\n"
        "COUNT = [0]\n"
        "@procedure\n"
        "def count():\n"
        "    COUNT[0] += 1\n"
        "    print(VERSION, COUNT[0])\n"
    )
    util.add_user_module(variable_storage, "um_counter", src.replace("VERSION", "'v1'"))
    try:
        res1 = util.run_procedure(sandbox, "um_counter.count")
        res2 = util.run_procedure(sandbox, "um_counter.count")
        assert list(res1.printed) == list(res2.printed) == ["v1 1"]
        util.add_user_module(variable_storage, "um_counter", src.replace("VERSION", "'v2'"))
        assert list(util.run_procedure(sandbox, "um_counter.count").printed) == ["v2 1"]
    finally:
        variable_storage.delete_variable("user_module", "um_counter")


def _sim_joint_position(mini_sim):
    return np.rad2deg(mini_sim.robot_state.PeekInValue()[0].joint_position)


def test_robot_through_module(sim_devices, cell_modules, variable_storage, sandbox, mini_sim):
    """A real robot run: a setup procedure selects the robot for its caller (context_vars is shared), and a module
    procedure moves the simulator robot"""
    util.add_procedure(
        variable_storage,
        "test_um_robot",
        "\n".join(
            [
                "def test_um_robot():",
                "    um_cell_utils.setup()",
                "    um_cell_utils.goto_slot(1)",
                "    print(robot_get_joint_position())",
                "    proc_result_set(proc_last_result_get())",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_um_robot", timeout=120)
    target = [12.0, -82.0, 82.0, -90.0, -80.0, 10.0]
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)
    assert res.printed[:2] == ["setup done", "at slot 1"]
    np.testing.assert_allclose(json.loads(res.printed[2]), np.deg2rad(target), atol=0.01)
    assert res.result_code == "SUCCESS"


def test_sandbox_lists(cell_modules, variable_storage, sandbox):
    """The sandbox lists the procedures, functions, blocks and toolbox, with the user modules and a generated call
    block for each procedure"""
    util.add_procedure(variable_storage, "test_um_listed", "def test_um_listed(a, b):\n    pass\n", "pyri")
    procedures = {p["name"]: p for p in json.loads(sandbox.getf_procedures())}
    assert procedures["test_um_listed"]["parameters"] == [{"name": "a", "type": "any"}, {"name": "b", "type": "any"}]
    goto = procedures["um_cell_utils.goto_slot"]
    assert goto["kind"] == "module" and goto["parameters"] == [{"name": "slot", "type": "int"}]

    functions = {f["name"] for f in json.loads(sandbox.getf_sandbox_functions())["all_functions"]}
    assert {"um_add", "um_slot_joints", "time_wait"} <= functions

    blocks = {b["name"]: b for b in json.loads(sandbox.getf_blockly_blocks())}
    assert "um_slot_joints" in blocks
    assert blocks["procedure_call_um_cell_utils__goto_slot"]["sandbox_function_name"] == "um_cell_utils.goto_slot"
    assert "procedure_call_test_um_listed" in blocks

    toolbox = json.loads(sandbox.getf_blockly_toolbox())
    names = [c.get("name") for c in toolbox["contents"]]
    assert "Cell" in names
    proc_cat = toolbox["contents"][names.index("Procedures")]
    sub = {c["name"]: c for c in proc_cat["contents"] if c.get("kind") == "category"}
    assert {"kind": "block", "type": "procedure_call_um_cell_utils__goto_slot"} in sub["um_cell_utils"]["contents"]

    # The lists follow changes
    util.add_user_module(variable_storage, "um_listed_broken", "X = 1\ndef broken(:\n")
    try:
        diagnostics = json.loads(sandbox.getf_user_module_diagnostics())
        [d] = [d for d in diagnostics if d["source_name"] == "um_listed_broken"]
        # A record with the source, line and column, so clients don't parse the text
        assert (d["source_type"], d["line"]) == ("user_module", 2) and d["column"] > 0
        assert d["message"].startswith('User module "um_listed_broken" failed to load: SyntaxError')
        assert "Traceback" in d["text"] and d["related"] == []
    finally:
        variable_storage.delete_variable("user_module", "um_listed_broken")
    assert not any(d["source_name"] == "um_listed_broken" for d in json.loads(sandbox.getf_user_module_diagnostics()))

    # A stored procedure that can't be parsed: a record on the procedure
    util.add_procedure(variable_storage, "test_um_bad_proc", "def test_um_bad_proc():\n    x = (\n", "pyri")
    try:
        diagnostics = json.loads(sandbox.getf_user_module_diagnostics())
        [d] = [d for d in diagnostics if d["source_name"] == "test_um_bad_proc"]
        assert d["source_type"] == "procedure" and d["line"] == 2 and d["column"] > 0
    finally:
        variable_storage.delete_variable("procedure", "test_um_bad_proc")


def test_blockly_call_block(cell_modules, variable_storage, sandbox):
    """A Blockly procedure calls a module procedure and a stored procedure through the generated call blocks"""
    util.add_procedure(
        variable_storage,
        "test_um_called_by_blockly",
        "def test_um_called_by_blockly(n):\n    print('called ' + str(n))\n    proc_result_set('DONE')\n",
        "pyri",
    )

    def num(n, i):
        return {"block": {"type": "math_number", "id": i, "fields": {"NUM": n}}}

    util.add_procedure(
        variable_storage,
        "test_um_blockly_caller",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_um_blockly_caller"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "procedure_call_um_cell_utils__goto_slot",
                                    "id": "c1",
                                    "inputs": {"SLOT": num(9, "n1")},
                                    "next": {
                                        "block": {
                                            "type": "procedure_call_test_um_called_by_blockly",
                                            "id": "c2",
                                            "inputs": {"N": num(5, "n2")},
                                            "next": {
                                                "block": {
                                                    "type": "text_print",
                                                    "id": "p",
                                                    "inputs": {
                                                        "TEXT": {"block": {"type": "proc_last_result_get", "id": "r"}}
                                                    },
                                                }
                                            },
                                        }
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
    res = util.run_procedure(sandbox, "test_um_blockly_caller")
    assert list(res.printed) == ["called 5", "DONE"]


def test_package_user_module(sandbox):
    """A package's user module (pyri-example-plugin's example_cell, entry point pyri.user_modules) runs like a stored
    one"""
    procedures = {p["name"] for p in json.loads(sandbox.getf_procedures())}
    if "example_cell.greet" not in procedures:
        pytest.skip("pyri-example-plugin is not installed")
    res = util.run_procedure(sandbox, "example_cell.greet", ["arm", "2"])
    assert list(res.printed) == ["Hello, arm!", "Hello, arm!"]
    assert res.result_code == "SUCCESS"
    # With no arguments, as from the procedure list or a program step: the default values
    res = util.run_procedure(sandbox, "example_cell.greet")
    assert list(res.printed) == ["Hello, world!"]
    greet = [p for p in json.loads(sandbox.getf_procedures()) if p["name"] == "example_cell.greet"][0]
    assert greet["parameters"][0] == {"name": "name", "type": "str", "default": "world"}
    toolbox = json.loads(sandbox.getf_blockly_toolbox())
    proc_cat = [c for c in toolbox["contents"] if c.get("name") == "Procedures"][0]
    module_cat = [c for c in proc_cat["contents"] if c.get("name") == "example_cell"][0]
    entry = [e for e in module_cat["contents"] if e["type"] == "procedure_call_example_cell__greet"][0]
    assert entry["inputs"]["TIMES"] == {"shadow": {"type": "math_number", "fields": {"NUM": 1}}}


def test_program_step_runs_module_procedure(cell_modules, variable_storage, sandbox, program_master):
    """A step of the main program runs a module procedure, with its arguments"""
    util.add_global(variable_storage, "um_program_trace", "string", "")
    util.add_user_module(
        variable_storage,
        "um_steps",
        "from pyri.user_module import procedure\n"
        "from pyri.sandbox_functions.sandbox_functions import global_variable_get, global_variable_set\n"
        "@procedure\n"
        "def mark(letter: str):\n"
        "    global_variable_set('um_program_trace', global_variable_get('um_program_trace') + letter)\n",
    )
    try:
        program = util.make_program(program_master, [("step_a", "um_steps.mark")])
        program.steps[0].procedure_args = ["z"]
        persistence, protection = util._var_consts(variable_storage)
        variable_storage.add_variable3(
            util.new_variable_definition(
                util.RRN,
                variable_storage,
                "program",
                "main",
                "tech.pyri.program_master.PyriProgram",
                util.RR.VarValue(program, "tech.pyri.program_master.PyriProgram"),
                ["system:program"],
                persistence=persistence["const"],
                doc="integration test",
            ),
            True,
        )
        program_master.load_program("main")
        program_master.clear_step_pointer()
        program_master.run()
        util.wait_for(
            lambda: variable_storage.getf_variable_value("globals", "um_program_trace").data == "z",
            timeout=60,
            message="the program did not run the module procedure",
        )
        flags = util.RRN.GetConstants("tech.pyri.program_master", program_master)["PyriProgramStateFlags"]
        util.wait_for(
            lambda: program_master.program_state.PeekInValue()[0].program_state_flags & flags["stopped"],
            timeout=30,
            message="the program did not stop",
        )
    finally:
        variable_storage.delete_variable("user_module", "um_steps")


def test_lists_while_a_procedure_runs(cell_modules, variable_storage, sandbox):
    """While a procedure runs, the lists still include the user modules (from the run's modules)"""
    util.add_procedure(variable_storage, "test_um_slow", "def test_um_slow():\n    time_wait(4)\n", "pyri")
    # Change a module, so the lists can't come from the cache
    util.add_user_module(variable_storage, "um_while_running", "X = 1\n")
    t = threading.Thread(target=util.run_procedure, args=(sandbox, "test_um_slow"), daemon=True)
    t.start()
    try:
        time.sleep(1.5)
        procedures = {p["name"] for p in json.loads(sandbox.getf_procedures())}
        assert "um_cell_utils.goto_slot" in procedures
        diagnostics = json.loads(sandbox.getf_user_module_diagnostics())
        assert not any("not listed while a procedure runs" in d["message"] for d in diagnostics)
    finally:
        t.join(30)
        variable_storage.delete_variable("user_module", "um_while_running")


def _stop_while_running(sandbox, name):
    errors = []

    def run():
        try:
            util.run_procedure(sandbox, name, timeout=60)
        except Exception as e:
            errors.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    time.sleep(1.5)
    sandbox.stop_all()
    t.join(15)
    assert not t.is_alive(), f"{name} was not stopped"
    assert errors and "stopped" in str(errors[0]).lower()


def test_stop_tight_loops(variable_storage, sandbox):
    """Stop interrupts a loop that calls no function, in a procedure and in a user module, and the sandbox can run
    again afterwards"""
    util.add_procedure(
        variable_storage,
        "test_um_tight_loop",
        "def test_um_tight_loop():\n    n = 0\n    while True:\n        n = n + 1\n",
        "pyri",
    )
    util.add_user_module(
        variable_storage,
        "um_loop",
        "from pyri.user_module import procedure\n@procedure\ndef spin():\n    while True:\n        pass\n",
    )
    try:
        _stop_while_running(sandbox, "test_um_tight_loop")
        _stop_while_running(sandbox, "um_loop.spin")
        util.add_procedure(
            variable_storage, "test_um_after_stop", "def test_um_after_stop():\n    print('ok')\n", "pyri"
        )
        assert list(util.run_procedure(sandbox, "test_um_after_stop").printed) == ["ok"]
    finally:
        variable_storage.delete_variable("user_module", "um_loop")


def test_sandbox_functions_module_field(cell_modules, sandbox):
    functions = {f["name"]: f for f in json.loads(sandbox.getf_sandbox_functions())["all_functions"]}
    assert functions["um_add"]["module"] == "um_cell_utils"
    assert functions["time_wait"]["module"] is None


def test_counter_module(pyri_core, raw_service, variable_storage, sandbox):
    """The example user module tests/user_modules/counter_cell.py drives the raw counter service, added as a device by
    its URL: procedures call its sandbox functions, and its procedure runs by name"""
    from pathlib import Path

    src = (Path(__file__).parent / "user_modules" / "counter_cell.py").read_text()
    util.add_user_module(variable_storage, "counter_cell", src)
    pyri_core.add_service_url(util.RAW_SERVICE_URL, "counter", [])
    try:
        start = int(raw_service.count)
        res = util.run_procedure(sandbox, "counter_cell.count_up", ["2"])
        assert res.result_code == "DONE"
        assert int(raw_service.count) == start + 2
        assert util.run_procedure(sandbox, "counter_cell.count_up", ["0"]).result_code == "EMPTY"

        util.add_procedure(
            variable_storage,
            "test_counter_calls",
            "def test_counter_calls():\n"
            "    before = counter_get()\n"
            "    after = counter_increment('counter')\n"
            "    proc_result_set('OK' if after == before + 1 else 'BAD')\n",
            "pyri",
        )
        assert util.run_procedure(sandbox, "test_counter_calls").result_code == "OK"
        assert int(raw_service.count) == start + 3
    finally:
        pyri_core.remove_device("counter")
        variable_storage.delete_variable("user_module", "counter_cell")
