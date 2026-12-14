"""Integration tests of the PyRI services, run by pyri-core, with the mini training simulator as the robot cell"""

import json
import threading
import time
import uuid

import numpy as np
import pytest
import RobotRaconteur as RR

import pyri_test_util as util
from pyri.util.procedures import ACTION_STATUS_COMPLETE, ACTION_STATUS_RUNNING
from pyri.util.variable_storage import new_variable_definition


def test_default_devices_active(pyri_core):
    active = {d.nickname for d in pyri_core.getf_active_devices()}
    assert util.DEFAULT_DEVICES <= active


def test_active_devices_wait(pyri_core):
    active = {d.nickname for d in pyri_core.getf_active_devices()}
    assert {d.nickname for d in pyri_core.getf_active_devices_wait(1)} == active
    # The wait is capped below the request timeout
    assert {d.nickname for d in pyri_core.getf_active_devices_wait(-1)} == active


def test_startup_has_no_device_manager_errors(pyri_core, pyri_logs):
    # The services wait for the device manager and its variable storage at startup, instead of printing a traceback
    # for each early call
    log = (pyri_logs / "pyri_core.txt").read_text(errors="replace")
    assert "No clients connected" not in log
    assert "Subscription not found" not in log


def test_sim_devices_detected(pyri_core):
    def detected():
        names = {str(d.device.name) for d in pyri_core.getf_detected_devices()}
        return set(util.SIM_DEVICES.values()) <= names

    util.wait_for(detected, timeout=60, message="the simulator devices were not detected")


def test_sim_devices_added(sim_devices):
    active = {d.nickname: d for d in sim_devices.getf_active_devices()}
    for nickname, device_name in util.SIM_DEVICES.items():
        assert nickname in active
        assert str(active[nickname].device.name) == device_name


def test_devices_states_wire(sim_devices):
    """The devices states service streams its state on the devices_states wire, and reports its update rate"""
    devices_states = util.connect(util.DEVICES_STATES_URL)
    wire = devices_states.devices_states.Connect()
    try:
        first = util.wait_for(
            lambda: wire.InValueValid and wire.InValue.seqno,
            timeout=10,
            message="no value received on the devices_states wire",
        )
        util.wait_for(lambda: wire.InValue.seqno > first, timeout=10, message="the devices_states wire stopped")
        assert set(util.SIM_DEVICES) <= set(wire.InValue.devices_states)
    finally:
        wire.Close()
    assert devices_states.isoch_info.update_rate == 10.0


def test_variable_storage(variable_storage):
    util.add_global(variable_storage, "test_number", "double", np.array([1.5]))
    util.add_global(variable_storage, "test_string", "string", "hello")
    assert variable_storage.getf_variable_value("globals", "test_number").data[0] == 1.5
    assert variable_storage.getf_variable_value("globals", "test_string").data == "hello"
    variable_storage.setf_variable_value("globals", "test_string", RR.VarValue("world", "string"))
    assert variable_storage.getf_variable_value("globals", "test_string").data == "world"
    assert "test_string" in variable_storage.getf_variable_names("globals")
    assert "test_number" in variable_storage.filter_variables("globals", "^test_n", [])
    variable_storage.delete_variable("globals", "test_number")
    assert "test_number" not in variable_storage.getf_variable_names("globals")


def test_variable_changes(variable_storage):
    """getf_variable_changes reports changes to variables as they happen, filtered by a MongoDB query"""
    change_types = {
        v: k
        for k, v in RR.RobotRaconteurNode.s.GetConstants("tech.pyri.variable_storage", variable_storage)[
            "VariableChangeType"
        ].items()
    }
    gen = variable_storage.getf_variable_changes('{"device": "globals", "name": "changes_test"}')
    try:
        util.add_global(variable_storage, "other_changes_test", "string", "x")  # Filtered out
        util.add_global(variable_storage, "changes_test", "string", "a")
        variable_storage.setf_variable_value("globals", "changes_test", RR.VarValue("b", "string"))
        info = variable_storage.getf_variable_info("globals", "changes_test")
        variable_storage.delete_variable("globals", "changes_test")
        got = []
        t = time.monotonic()
        while len(got) < 3 and time.monotonic() - t < 30:
            res = gen.Next()
            assert res.complete
            got.extend(res.changes)
        assert [(change_types[c.change_type], c.name) for c in got] == [
            ("added", "changes_test"),
            ("value", "changes_test"),
            ("deleted", "changes_test"),
        ]
        # A change carries the variable's updated_on, so a client can tell whether it has the latest value
        assert got[1].updated_on[0]["seconds"] == info.updated_on[0]["seconds"]
        assert got[1].updated_on[0]["nanoseconds"] == info.updated_on[0]["nanoseconds"]
    finally:
        gen.Close()
        variable_storage.delete_variable("globals", "other_changes_test")

    with pytest.raises(RR.InvalidArgumentException):
        variable_storage.getf_variable_changes('{"name": {"$regex": "x"}}')


def test_variable_tags_and_queries(variable_storage):
    """Tags are checked against the tag definitions, and queries are MongoDB filters over the variables"""
    categories = {c.category: c for c in variable_storage.getf_tag_categories()}
    assert {"kind", "procedure", "bundle", "display", "system"} <= set(categories)
    assert categories["image_capture"].bundle_attribute
    assert "joint_pose" in {d.name for d in variable_storage.getf_tag_definitions("kind")}

    util.add_global(variable_storage, "tags_test_pose", "double[]", np.zeros(6), tags=["kind:joint_pose"])
    try:
        filt = json.dumps({"device": "globals", "tags": "kind:joint_pose"})
        assert "tags_test_pose" in [v.name for v in variable_storage.query_variables(filt)]
        assert variable_storage.query_variables_count(filt) >= 1
        assert variable_storage.query_tag_values('{"device": "globals"}', "kind")["joint_pose"] >= 1

        # An undefined tag is refused until it is defined
        with pytest.raises(RR.RobotRaconteurException) as e:
            variable_storage.update_variable_tags("globals", "tags_test_pose", [], ["kind:integration_test_kind"])
        assert "VariableTagNotDefined" in e.value.errorname
        definition = RR.RobotRaconteurNode.s.NewStructure("tech.pyri.variable_storage.TagDefinition", variable_storage)
        definition.category = "kind"
        definition.name = "integration_test_kind"
        definition.doc = "integration test"
        definition.color = ""
        definition.param_type = "none"
        definition.source = ""
        definition.extended = {}
        variable_storage.add_tag_definition(definition)
        variable_storage.update_variable_tags(
            "globals", "tags_test_pose", ["kind:joint_pose"], ["kind:integration_test_kind"]
        )
        assert list(variable_storage.getf_variable_info("globals", "tags_test_pose").tags) == [
            "kind:integration_test_kind"
        ]
    finally:
        variable_storage.delete_variable("globals", "tags_test_pose")
        try:
            variable_storage.delete_tag_definition("kind", "integration_test_kind")
        except Exception:
            pass

    with pytest.raises(RR.RobotRaconteurException):
        variable_storage.query_variables('{"device": ')


def test_bundles(variable_storage):
    """Bundles are bundle: tags: members sort by their key, and deleting a bundle can delete its members"""
    for i in (2, 1, 10):
        util.add_global(variable_storage, f"bundle_test_{i}", "string", str(i))
    for i in (2, 1, 10):
        variable_storage.add_to_bundle("globals", "bundle_test", f"bundle_test_{i}", str(i))
    assert "bundle_test" in variable_storage.getf_bundle_names("globals")
    members = variable_storage.getf_bundle_variables("globals", "bundle_test")
    assert [m.name for m in members] == ["bundle_test_1", "bundle_test_2", "bundle_test_10"]
    variable_storage.remove_from_bundle("globals", "bundle_test", "bundle_test_10")
    assert "bundle:bundle_test=10" not in variable_storage.getf_variable_info("globals", "bundle_test_10").tags
    variable_storage.delete_bundle("globals", "bundle_test", True)
    names = variable_storage.getf_variable_names("globals")
    assert "bundle_test_1" not in names and "bundle_test_2" not in names
    assert "bundle_test_10" in names
    assert "bundle_test" not in variable_storage.getf_bundle_names("globals")
    variable_storage.delete_variable("globals", "bundle_test_10")


def test_sandbox_pyri_procedure(variable_storage, sandbox):
    util.add_procedure(
        variable_storage,
        "test_pyri_procedure",
        "\n".join(
            [
                "def test_pyri_procedure(a, b):",
                '    print("sum: " + str(int(a) + int(b)))',
                "    print(sorted([3, 1, 2]))",
                '    proc_result_set("MY_RESULT")',
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_pyri_procedure", ["2", "3"])
    assert list(res.printed) == ["sum: 5", "[1, 2, 3]"]
    assert res.result_code == "MY_RESULT"


def test_sandbox_print_multiple_values(variable_storage, sandbox):
    """print() in a procedure takes several values, sep and end, like Python's print; each call is one line"""
    util.add_procedure(
        variable_storage,
        "test_print_values",
        "def test_print_values():\n    print('sum', 2 + 3, [1, 2])\n    print('a', 'b', sep=', ')\n",
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_print_values")
    assert list(res.printed) == ["sum 5 [1, 2]", "a, b"]


def test_sandbox_output_starts_at_getf_output(variable_storage, sandbox):
    """getf_output sends the output made after it was called, even output made before its first Next(); that first
    Next() returns at once"""
    util.add_procedure(
        variable_storage,
        "test_output_start",
        "def test_output_start():\n    print('output start marker')\n    raise ValueError('output start error')\n",
        "pyri",
    )
    util.add_procedure(
        variable_storage, "test_output_before", "def test_output_before():\n    print('before')\n", "pyri"
    )
    util.run_procedure(sandbox, "test_output_before")

    gen = sandbox.getf_output()
    try:
        with pytest.raises(Exception, match="output start error"):
            util.run_procedure(sandbox, "test_output_start")
        t = time.monotonic()
        out = [o.output for o in gen.Next().output_list]
        assert time.monotonic() - t < 2
    finally:
        gen.Close()
    assert "before" not in out
    assert "output start marker" in out
    assert any("output start error" in o for o in out)


def _last_run_number(sandbox):
    gen = sandbox.getf_execution_state()
    try:
        return gen.Next().procedure_run_number
    finally:
        gen.Close()


def test_sandbox_output_run_number(variable_storage, sandbox):
    """Each output names its run: the procedure_run_number that execute_procedure's first status and
    getf_execution_state report, for the start, print, error and end outputs"""
    util.add_procedure(
        variable_storage, "test_run_number_ok", "def test_run_number_ok():\n    print('ok run')\n", "pyri"
    )
    util.add_procedure(
        variable_storage,
        "test_run_number_fail",
        "def test_run_number_fail():\n    print('fail run')\n    raise ValueError('run number error')\n",
        "pyri",
    )
    gen = sandbox.getf_output()
    try:
        gen.Next()
        # The first status of execute_procedure comes before the run starts, with its number; the result has it too
        ok_gen = sandbox.execute_procedure("test_run_number_ok", [])
        first = ok_gen.Next()
        assert first.action_status == ACTION_STATUS_RUNNING and list(first.printed) == []
        ok_run = first.procedure_run_number
        res = ok_gen.Next()
        assert res.action_status == ACTION_STATUS_COMPLETE and res.procedure_run_number == ok_run
        assert list(res.printed) == ["ok run"]
        ok_gen.Close()
        assert _last_run_number(sandbox) == ok_run

        # A failed run raises from the second Next(), but the client already knows its number
        fail_gen = sandbox.execute_procedure("test_run_number_fail", [])
        fail_run = fail_gen.Next().procedure_run_number
        with pytest.raises(Exception, match="run number error"):
            fail_gen.Next()
        assert _last_run_number(sandbox) == fail_run
        out = []
        t_end = time.monotonic() + 30
        while time.monotonic() < t_end and not any("run number error" in o.output for o in out):
            out.extend(gen.Next().output_list)
    finally:
        gen.Close()

    assert ok_run > 0 and fail_run == ok_run + 1
    ok = [o for o in out if o.procedure_name == "test_run_number_ok"]
    fail = [o for o in out if o.procedure_name == "test_run_number_fail"]
    assert [o.output for o in ok] == [
        'Procedure "test_run_number_ok" started',
        "ok run",
        'Procedure "test_run_number_ok" complete',
    ]
    assert {o.procedure_run_number for o in ok} == {ok_run}
    assert "fail run" in [o.output for o in fail] and any("run number error" in o.output for o in fail)
    assert {o.procedure_run_number for o in fail} == {fail_run}


def test_sandbox_restricted(variable_storage, sandbox):
    """The sandbox does not let procedures import modules"""
    util.add_procedure(variable_storage, "test_restricted", "def test_restricted():\n    import os\n", "pyri")
    with pytest.raises(Exception, match="import"):
        util.run_procedure(sandbox, "test_restricted")


def test_sandbox_blockly_procedure(variable_storage, sandbox):
    util.add_procedure(
        variable_storage,
        "test_blockly_procedure",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_blockly_procedure"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "text_print",
                                    "id": "print",
                                    "inputs": {
                                        "TEXT": {
                                            "block": {
                                                "type": "math_arithmetic",
                                                "id": "add",
                                                "fields": {"OP": "MULTIPLY"},
                                                "inputs": {
                                                    "A": {
                                                        "block": {
                                                            "type": "math_number",
                                                            "id": "a",
                                                            "fields": {"NUM": 6},
                                                        }
                                                    },
                                                    "B": {
                                                        "block": {
                                                            "type": "math_number",
                                                            "id": "b",
                                                            "fields": {"NUM": 7},
                                                        }
                                                    },
                                                },
                                            }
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
    res = util.run_procedure(sandbox, "test_blockly_procedure")
    assert list(res.printed) == ["42"]
    assert res.result_code == "SUCCESS"


def test_sandbox_tags_bundles_configurations(variable_storage, sandbox):
    """The sandbox functions for tags, bundles, configurations and queries"""
    src = "\n".join(
        [
            "def test_sandbox_tags():",
            '    global_variable_add("sbx_b", "number", 2.0, "temporary", None, ["bundle:sbx=2"])',
            '    global_variable_add("sbx_a", "number", 1.0, "temporary", None, ["bundle:sbx=1"])',
            '    global_variable_add("sbx_c", "string", "c", "temporary", None)',
            '    global_bundle_add("sbx", "sbx_c", 10)',
            '    print(global_bundle_variables("sbx"))',
            '    print("sbx" in global_bundle_names())',
            '    global_variable_tag_add("sbx_a", "kind:joint_pose")',
            '    print(global_variable_tags("sbx_a"))',
            '    print(global_variables_with_tag("kind:joint_pose"))',
            '    print(global_variable_query({"tags": "kind:joint_pose", "tag": {"$elemMatch": {"category": "bundle", "name": "sbx"}}}))',
            '    print(global_variable_query_count({"$expr": {"$eq": [{"$indexOfBytes": ["$name", "sbx_"]}, 0]}}))',
            '    global_variable_tag_remove("sbx_a", "kind:joint_pose")',
            '    global_bundle_remove("sbx", "sbx_c")',
            '    print(global_bundle_variables("sbx"))',
            "    print(config_current())",
            '    print(global_variable_get_for_config("sbx_b", "default"))',
            '    for n in ["sbx_a", "sbx_b", "sbx_c"]:',
            "        global_variable_delete(n)",
        ]
    )
    util.add_procedure(variable_storage, "test_sandbox_tags", src, "pyri")
    res = util.run_procedure(sandbox, "test_sandbox_tags")
    assert list(res.printed) == [
        "['sbx_a', 'sbx_b', 'sbx_c']",
        "True",
        "['bundle:sbx=1', 'kind:joint_pose']",
        "['sbx_a']",
        "['sbx_a']",
        "3",
        "['sbx_a', 'sbx_b']",
        "default",
        "2.0",
    ]


def test_sandbox_tags_blocks(variable_storage, sandbox):
    """The Globals blocks for configurations and tags"""
    util.add_global(variable_storage, "blk_tagged", "string", "x", tags=["bundle:blk"])

    def block(block_type, fields=None, inputs=None, next_block=None):
        b = {"type": block_type, "id": block_type + str(id(fields)), "fields": fields or {}}
        if inputs:
            b["inputs"] = inputs
        if next_block:
            b["next"] = {"block": next_block}
        return b

    def print_block(value, next_block=None):
        return block("text_print", inputs={"TEXT": {"block": value}}, next_block=next_block)

    stack = print_block(
        block("config_current"),
        print_block(block("global_variables_with_tag", {"TAG": "bundle:blk"})),
    )
    proc = block("procedures_defnoreturn", {"NAME": "test_tags_blocks"}, {"STACK": {"block": stack}})
    util.add_procedure(
        variable_storage, "test_tags_blocks", {"blocks": {"languageVersion": 0, "blocks": [proc]}}, "blockly"
    )
    try:
        res = util.run_procedure(sandbox, "test_tags_blocks")
        assert list(res.printed) == ["default", "['blk_tagged']"]
    finally:
        variable_storage.delete_variable("globals", "blk_tagged")


def test_pose_rpy_radians(pyri_core, variable_storage, sandbox):
    """Pose roll, pitch and yaw are in radians in the geometry sandbox functions (REP 103), and procedures that
    work in degrees convert"""
    util.add_procedure(
        variable_storage,
        "test_pose_rpy",
        "\n".join(
            [
                "def test_pose_rpy():",
                "    p = geometry_pose_new(1, 2, 3, 0.1, 0.2, 0.3)",
                "    print(geometry_pose_component_get(p, 'X'))",
                "    print(geometry_pose_component_get(p, 'R_R'))",
                "    print(geometry_pose_component_get(p, 'R_P'))",
                "    print(geometry_pose_component_get(p, 'R_Y'))",
                "    p = geometry_pose_component_set(p, 'R_Y', geometry_degrees_to_radians(90))",
                "    print(geometry_radians_to_degrees(geometry_pose_component_get(p, 'R_Y')))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_pose_rpy")
    np.testing.assert_allclose([float(v) for v in res.printed[:4]], [1, 0.1, 0.2, 0.3], atol=1e-9)
    assert float(res.printed[4]) == pytest.approx(90)


def test_rox_and_linalg_functions(pyri_core, variable_storage, sandbox):
    """The rox and np globals (sandbox guard plugins) and the linalg/geometry functions built on them, in the
    sandbox service"""
    util.add_procedure(
        variable_storage,
        "test_rox_linalg",
        "\n".join(
            [
                "def test_rox_linalg():",
                "    T = rox.Transform(rox.rot([0, 0, 1], np.pi / 2), [1, 0, 0])",
                "    p = geometry_transform_to_pose(T * T.inv() * T)",
                "    print(geometry_pose_component_get(p, 'R_Y'))",
                "    print(rox.R2rpy(geometry_pose_to_transform(p).R)[2])",
                "    print(linalg_norm(geometry_pose_transform_point(p, [0, 2, 0])))",
                "    b = geometry_pose_new(0, 0, 1, 0, 0, 0)",
                "    print(geometry_pose_distance(p, b))",
                "    print(geometry_pose_rotation_angle(p, b))",
                "    q = geometry_pose_interpolate(p, b, 0.5)",
                "    print(geometry_pose_component_get(q, 'R_Y'))",
                "    print(linalg_angle_between([1, 0, 0], [0, 1, 0]))",
                "    print(linalg_is_close(np.linalg.norm([3, 4]), 5, 1e-9))",
                "    print(linalg_max([3, 4]))",
                "    usv = linalg_matrix_svd([[3, 0], [0, 4], [0, 0]])",
                "    print(usv[1][0])",
                "    print(linalg_is_close(usv[0][:, 0:2] @ np.diag(usv[1]) @ usv[2], [[3, 0], [0, 4], [0, 0]], 1e-12))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_rox_linalg")
    values = [float(v) if v != "True" else 1.0 for v in res.printed]
    np.testing.assert_allclose(
        values, [np.pi / 2, np.pi / 2, 1, np.sqrt(2), np.pi / 2, np.pi / 4, np.pi / 2, 1, 4, 4, 1], atol=1e-9
    )


def test_rox_writes_refused(pyri_core, variable_storage, sandbox):
    """rox.Transform values can't be modified in procedures"""
    util.add_procedure(
        variable_storage,
        "test_rox_write",
        "\n".join(["def test_rox_write():", "    T = rox.identity_transform()", "    T.p = [1, 2, 3]"]),
        "pyri",
    )
    with pytest.raises(Exception, match="attribute-less object"):
        util.run_procedure(sandbox, "test_rox_write")


def _sim_joint_position(mini_sim):
    """The simulator robot's joint position, in degrees (for readable test values)"""
    return np.rad2deg(mini_sim.robot_state.PeekInValue()[0].joint_position)


def test_robot_movej(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_movej in a procedure moves the simulator robot through the robotics motion service. Joint positions
    are in radians: robot_movej takes them and robot_get_joint_position returns them."""
    target = [10.0, -80.0, 80.0, -90.0, -80.0, 15.0]
    util.add_procedure(
        variable_storage,
        "test_movej",
        "\n".join(
            [
                "def test_movej():",
                f"    robot_movej({np.deg2rad(target).tolist()!r}, 100, True)",
                "    print(robot_get_joint_position())",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_movej", timeout=120)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)
    printed = json.loads(res.printed[-1])
    np.testing.assert_allclose(printed, np.deg2rad(target), atol=0.01)


def test_robot_movej_degrees(sim_devices, variable_storage, sandbox, mini_sim):
    """A procedure that works in degrees converts with geometry_degrees_to_radians and
    geometry_radians_to_degrees"""
    target = [5.0, -85.0, 85.0, -90.0, -85.0, 10.0]
    util.add_procedure(
        variable_storage,
        "test_movej_degrees",
        "\n".join(
            [
                "def test_movej_degrees():",
                f"    robot_movej(geometry_degrees_to_radians({target!r}), 100, True)",
                "    print(geometry_radians_to_degrees(robot_get_joint_position()))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_movej_degrees", timeout=120)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)
    np.testing.assert_allclose(json.loads(res.printed[-1]), target, atol=0.5)


def _run_state(sandbox):
    """The sandbox's run state name: running, completed, error, stopped..."""
    names = {
        v: k
        for k, v in RR.RobotRaconteurNode.s.GetConstants("tech.pyri.sandbox", sandbox)["ProcedureRunStateCode"].items()
    }
    gen = sandbox.getf_execution_state()
    try:
        s = gen.Next()
    finally:
        gen.Close()
    return names[s.run_state], s.error_message


def _run_procedure_in_thread(sandbox, name, timeout=120):
    result = {}

    def run():
        try:
            result["res"] = util.run_procedure(sandbox, name, timeout=timeout)
        except Exception as e:
            result["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, result


def _halt_sim_robot_while_moving(mini_sim):
    """Wait until the simulator robot moves, then halt it: the motion fails partway"""
    start = _sim_joint_position(mini_sim)
    util.wait_for(
        lambda: np.max(np.abs(_sim_joint_position(mini_sim) - start)) > 1.0, 30, "robot moving", interval=0.05
    )
    modes = RR.RobotRaconteurNode.s.GetConstants("com.robotraconteur.robotics.robot", mini_sim)["RobotCommandMode"]
    mini_sim.command_mode = modes["halt"]


def test_robot_movej_background(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_movej with wait False returns at once; time_wait_for_completion waits for the motion"""
    target = [-10.0, -70.0, 70.0, -90.0, -90.0, 0.0]
    util.add_procedure(
        variable_storage,
        "test_movej_background",
        "\n".join(
            [
                "def test_movej_background():",
                f"    robot_movej({np.deg2rad(target).tolist()!r}, 100, False)",
                "    print('started')",
                "    time_wait_for_completion('robot', 60)",
                "    print(geometry_radians_to_degrees(robot_get_joint_position()))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_movej_background", timeout=120)
    assert res.printed[0] == "started"
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)
    np.testing.assert_allclose(json.loads(res.printed[-1]), target, atol=0.5)


def test_robot_movej_background_fault(sim_devices, variable_storage, sandbox, mini_sim):
    """A background motion that fails partway: time_wait_for_completion raises the error"""
    util.add_procedure(
        variable_storage,
        "test_movej_bg_fault",
        "\n".join(
            [
                "def test_movej_bg_fault():",
                "    robot_movej(geometry_degrees_to_radians([60.0, -60.0, 60.0, -60.0, -60.0, 60.0]), 5, False)",
                "    time_wait_for_completion('robot', 60)",
                "    print('arrived')",
            ]
        ),
        "pyri",
    )
    t, result = _run_procedure_in_thread(sandbox, "test_movej_bg_fault")
    _halt_sim_robot_while_moving(mini_sim)
    t.join(60)
    assert not t.is_alive()
    assert "error" in result, result
    state, message = _run_state(sandbox)
    assert state == "error", message
    assert "Timeout" not in message
    # Halted partway
    assert np.max(np.abs(_sim_joint_position(mini_sim) - [60.0, -60.0, 60.0, -60.0, -60.0, 60.0])) > 5


def test_robot_movej_background_fault_not_waited(sim_devices, variable_storage, sandbox, mini_sim):
    """A background motion that fails partway, with no wait: the run ends with the error"""
    util.add_procedure(
        variable_storage,
        "test_movej_bg_fault_nowait",
        "\n".join(
            [
                "def test_movej_bg_fault_nowait():",
                "    robot_movej(geometry_degrees_to_radians([-60.0, -90.0, 90.0, -90.0, -90.0, -60.0]), 5, False)",
                "    time_wait(6)",
                "    print('done')",
            ]
        ),
        "pyri",
    )
    t, result = _run_procedure_in_thread(sandbox, "test_movej_bg_fault_nowait")
    _halt_sim_robot_while_moving(mini_sim)
    t.join(60)
    assert not t.is_alive()
    assert "error" in result, result
    state, message = _run_state(sandbox)
    assert state == "error", message
    assert 'device "robot" failed' in message
    assert np.max(np.abs(_sim_joint_position(mini_sim) - [-60.0, -90.0, 90.0, -90.0, -90.0, -60.0])) > 5


def test_robot_movej_background_stopped_when_procedure_ends(sim_devices, variable_storage, sandbox, mini_sim):
    """A procedure that ends without waiting for its background motion stops the robot, and completes"""
    target = [-70.0, -50.0, 50.0, -70.0, -70.0, -70.0]
    util.add_procedure(
        variable_storage,
        "test_movej_bg_end",
        "\n".join(
            [
                "def test_movej_bg_end():",
                f"    robot_movej(geometry_degrees_to_radians({target!r}), 5, False)",
                "    time_wait(1)",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_movej_bg_end")
    assert any('Stopped the action on device "robot"' in p for p in res.printed), list(res.printed)
    state, message = _run_state(sandbox)
    assert state == "completed", message
    time.sleep(1)
    stopped_at = _sim_joint_position(mini_sim)
    assert np.max(np.abs(stopped_at - target)) > 5
    time.sleep(1)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), stopped_at, atol=0.5)


def test_stop_during_blocking_motion(sim_devices, variable_storage, sandbox, mini_sim):
    """stop_all during robot_movej with wait True stops the robot at once and ends the run stopped"""
    target = [70.0, -50.0, 50.0, -70.0, -70.0, 70.0]
    util.add_procedure(
        variable_storage,
        "test_movej_stop",
        "\n".join(
            [
                "def test_movej_stop():",
                f"    robot_movej(geometry_degrees_to_radians({target!r}), 5, True)",
                "    print('arrived')",
            ]
        ),
        "pyri",
    )
    t, result = _run_procedure_in_thread(sandbox, "test_movej_stop")
    start = _sim_joint_position(mini_sim)
    util.wait_for(
        lambda: np.max(np.abs(_sim_joint_position(mini_sim) - start)) > 1.0, 30, "robot moving", interval=0.05
    )
    t0 = time.monotonic()
    sandbox.stop_all()
    # stop_all doesn't wait for the motion to end
    assert time.monotonic() - t0 < 1
    t.join(15)
    assert not t.is_alive()
    assert time.monotonic() - t0 < 2
    assert "error" in result, result
    state, message = _run_state(sandbox)
    assert state == "stopped", message
    # The robot stopped short of the target, and stays there
    stopped_at = _sim_joint_position(mini_sim)
    assert np.max(np.abs(stopped_at - target)) > 5
    time.sleep(1)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), stopped_at, atol=0.5)


def test_jog_cartesian(sim_devices, variable_storage, sandbox, mini_sim):
    """Cartesian jogging through the robotics jog service moves the robot, and stop_joints stops it"""
    from pyri.device_manager_client import DeviceManagerClient

    # Start from a pose with room to move up
    util.add_procedure(
        variable_storage,
        "test_jog_start",
        "\n".join(
            [
                "def test_jog_start():",
                "    robot_movej(geometry_degrees_to_radians([10.0, -80.0, 80.0, -90.0, -80.0, 15.0]), 100, True)",
            ]
        ),
        "pyri",
    )
    util.run_procedure(sandbox, "test_jog_start", timeout=120)

    d = DeviceManagerClient(util.DEVICE_MANAGER_URL, autoconnect=False)
    d.refresh_devices(5)
    d.connect_device("robotics_jog")
    jog_service = util.wait_for(
        lambda: d.get_device_client("robotics_jog", 1),
        timeout=30,
        message="could not connect to the robotics jog service",
    )
    jog = jog_service.get_jog("robot")
    jog.setf_jog_mode()
    # SpatialVelocity: angular x,y,z then linear x,y,z
    node = RR.RobotRaconteurNode.s
    vel_dtype = node.GetNamedArrayDType("com.robotraconteur.geometry.SpatialVelocity", jog_service)
    vel_up = node.ArrayToNamedArray(np.array([0, 0, 0, 0, 0, 1], dtype=np.float64), vel_dtype)

    q0 = _sim_joint_position(mini_sim)
    for _ in range(50):
        jog.jog_cartesian(vel_up, 50, "robot")
        time.sleep(0.01)
    jog.stop_joints()
    time.sleep(0.5)
    q1 = _sim_joint_position(mini_sim)
    assert np.max(np.abs(q1 - q0)) > 0.5, f"The robot did not move: {q0} -> {q1}"
    time.sleep(0.5)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), q1, atol=0.1)


def test_robot_motion_refuses_bad_arguments(sim_devices, variable_storage, sandbox, mini_sim):
    """The motion service checks the speed and the joint limits before it moves, and the procedure fails with the
    reason"""
    cases = {
        "test_movej_speed_0": ("robot_movej([0.1, -1.4, 1.4, -1.5, -1.4, 0.2], 0, True)", "speed percentage"),
        "test_movej_beyond_limits": ("robot_movej([0.0, -1.4, 1.4, -1.5, -1.4, 20.0], 50, True)", "outside the limits"),
        "test_movej_too_few_joints": ("robot_movej([0.0, -1.4, 1.4], 50, True)", "has 3 values"),
    }
    q0 = _sim_joint_position(mini_sim)
    for name, (call, message) in cases.items():
        util.add_procedure(variable_storage, name, f"def {name}():\n    {call}\n", "pyri")
        with pytest.raises(RR.RobotRaconteurException, match=message):
            util.run_procedure(sandbox, name, timeout=60)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), q0, atol=0.1)


def test_robot_get_end_pose_frame_any_case(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_get_end_pose takes "robot" or "world" in any case, as its docs say"""
    util.add_procedure(
        variable_storage,
        "test_end_pose_frames",
        "\n".join(
            [
                "def test_end_pose_frames():",
                "    a = robot_get_end_pose('robot')",
                "    b = robot_get_end_pose('ROBOT')",
                "    print(geometry_pose_component_get(a, 'X') == geometry_pose_component_get(b, 'X'))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_end_pose_frames", timeout=60)
    assert res.printed[-1] == "True"
    util.add_procedure(
        variable_storage,
        "test_end_pose_bad_frame",
        "def test_end_pose_bad_frame():\n    robot_get_end_pose('elbow')\n",
        "pyri",
    )
    with pytest.raises(RR.RobotRaconteurException, match='Unknown frame "elbow"'):
        util.run_procedure(sandbox, "test_end_pose_bad_frame", timeout=60)


def test_robot_get_kinematics(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_get_kinematics returns the simulator robot's rox.Robot: rox.fwdkin matches robot_get_end_pose("robot"),
    and the Jacobian and inverse kinematics work in a procedure"""
    util.add_procedure(
        variable_storage,
        "test_kinematics",
        "\n".join(
            [
                "def test_kinematics():",
                "    robot = robot_get_kinematics()",
                "    q = robot_get_joint_position()",
                "    T = rox.fwdkin(robot, q)",
                "    T2 = geometry_pose_to_transform(robot_get_end_pose('robot'))",
                "    print(T.isclose(T2, 1e-6))",
                "    print(rox.robotjacobian(robot, q).shape)",
                "    converged, sols = rox.iterative_invkin(robot, T, np.array(q) + 0.05)",
                "    print(converged)",
                "    print(T.isclose(rox.fwdkin(robot, sols[0]), 1e-3))",
                "    print(len(robot.joint_names) == len(q))",
                "    print(np.all(robot.joint_lower_limit < robot.joint_upper_limit))",
            ]
        ),
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_kinematics")
    assert list(res.printed) == ["True", "(6, 6)", "True", "True", "True", "True"]


def _add_robot_origin_calibration(variable_storage, name, xyz, rpy):
    """A robot origin calibration global, as the vision robot calibration stores it"""
    from RobotRaconteurCompanion.Util.GeometryUtil import GeometryUtil

    dtype = "com.robotraconteur.geometry.NamedPoseWithCovariance"
    named_pose = GeometryUtil(client_obj=variable_storage).xyz_rpy_to_named_pose(xyz, rpy, "world", "robot")
    pose = util.RRN.NewStructure(dtype, variable_storage)
    pose.pose = named_pose
    pose.covariance = np.zeros((6, 6))
    persistence, _ = util._var_consts(variable_storage)
    variable_storage.add_variable3(
        new_variable_definition(
            util.RRN,
            variable_storage,
            "globals",
            name,
            dtype,
            RR.VarValue(pose, dtype),
            [],
            persistence=persistence["normal"],
            doc="integration test",
        ),
        True,
    )


def test_robot_kinematics_functions(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_fwdkin, robot_invkin, robot_is_reachable, the joint limit functions, robot_jacobian and
    robot_condition_number on the simulator robot, in the robot and world frames"""
    calib = "test_kin_origin_calibration"
    _add_robot_origin_calibration(variable_storage, calib, [1.0, 2.0, 0.5], [0.0, 0.0, np.pi / 2])
    util.add_procedure(
        variable_storage,
        "test_kin_functions",
        "\n".join(
            [
                "def test_kin_functions():",
                f"    robot_set_origin_calibration('{calib}')",
                "    q = robot_get_joint_position()",
                "    for frame in ['robot', 'world']:",
                "        a = robot_fwdkin(q, frame)",
                "        b = robot_get_end_pose(frame)",
                "        print(geometry_pose_distance(a, b) < 1e-9)",
                "    r = robot_fwdkin(q, 'robot')",
                "    w = robot_fwdkin(q, 'world')",
                "    print(geometry_pose_get_position(r).tolist())",
                "    print(geometry_pose_get_position(w).tolist())",
                "    print(linalg_is_close(robot_invkin(robot_get_end_pose('world'), 'world'), q, 1e-6))",
                "    target = geometry_pose_multiply(r, geometry_pose_new(0.02, -0.01, 0.03, 0, 0, 0.1))",
                "    q2 = robot_invkin(target, 'robot')",
                "    print(geometry_pose_distance(robot_fwdkin(q2, 'robot'), target) < 1e-3)",
                "    print(geometry_pose_rotation_angle(robot_fwdkin(q2, 'robot'), target) < 1e-3)",
                "    print(robot_is_reachable(target, 'robot'))",
                "    far = geometry_pose_new(10, 0, 0, 0, 0, 0)",
                "    print(robot_is_reachable(far, 'robot'))",
                "    lower = robot_get_joint_limits('lower')",
                "    upper = robot_get_joint_limits('UPPER')",
                "    print(np.all(np.array(lower) < np.array(upper)))",
                "    print(len(robot_get_joint_limits('velocity')) == len(q))",
                "    print(robot_joint_position_in_limits(q))",
                "    print(robot_joint_position_in_limits(np.array(upper) + 0.1))",
                "    Jr = robot_jacobian(q, 'robot')",
                "    Jw = robot_jacobian(q, 'world')",
                "    Jf = robot_jacobian(q, 'flange')",
                "    print(Jr.shape)",
                "    print(linalg_is_close(Jw[3:6], geometry_rotation_matrix([0, 0, 1], np.pi / 2) @ Jr[3:6], 1e-9))",
                "    print(linalg_is_close(linalg_norm(Jf), linalg_norm(Jr), 1e-6))",
                "    c = robot_condition_number(q)",
                "    print(linalg_is_close(c, linalg_matrix_inv_cond(Jr), 1e-9))",
                "    print(c > 0 and c <= 1)",
            ]
        ),
        "pyri",
    )
    try:
        res = util.run_procedure(sandbox, "test_kin_functions", timeout=120)
        printed = list(res.printed)
        assert printed[0:2] == ["True", "True"]
        # The robot frame is rotated 90 degrees about z and moved by (1, 2, 0.5) in the world frame
        p_r = np.array(json.loads(printed[2]))
        p_w = np.array(json.loads(printed[3]))
        np.testing.assert_allclose(p_w, [-p_r[1] + 1.0, p_r[0] + 2.0, p_r[2] + 0.5], atol=1e-9)
        assert printed[4:] == [
            "True",
            "True",
            "True",
            "True",
            "False",
            "True",
            "True",
            "True",
            "False",
            "(6, 6)",
            "True",
            "True",
            "True",
            "True",
        ]
    finally:
        variable_storage.delete_variable("globals", calib)

    util.add_procedure(
        variable_storage,
        "test_kin_unreachable",
        "def test_kin_unreachable():\n    robot_invkin(geometry_pose_new(10, 0, 0, 0, 0, 0), 'robot')\n",
        "pyri",
    )
    with pytest.raises(RR.RobotRaconteurException, match="Could not solve inverse kinematics"):
        util.run_procedure(sandbox, "test_kin_unreachable", timeout=120)


def test_robot_tool_gripper(sim_devices, variable_storage, sandbox, mini_sim):
    """robot_tool_gripper opens and closes the active tool, as an action of the tool device"""
    util.add_procedure(
        variable_storage,
        "test_gripper",
        "def test_gripper():\n    robot_tool_gripper(1)\n    robot_tool_gripper(0)\n    print('done')\n",
        "pyri",
    )
    res = util.run_procedure(sandbox, "test_gripper", timeout=60)
    assert res.printed[-1] == "done"


def test_jog_errors_are_raised(sim_devices, variable_storage, sandbox, mini_sim):
    """The jog service raises its errors (joint limits, a joint that doesn't exist, the robot's own refusal) instead
    of printing them and returning as if it had moved"""
    from pyri.device_manager_client import DeviceManagerClient

    d = DeviceManagerClient(util.DEVICE_MANAGER_URL, autoconnect=False)
    d.refresh_devices(5)
    d.connect_device("robotics_jog")
    jog_service = util.wait_for(
        lambda: d.get_device_client("robotics_jog", 1),
        timeout=30,
        message="could not connect to the robotics jog service",
    )
    jog = jog_service.get_jog("robot")
    jog.setf_jog_mode()
    q0 = np.deg2rad(_sim_joint_position(mini_sim))

    beyond = q0.copy()
    beyond[5] = 20.0
    with pytest.raises(RR.InvalidArgumentException, match="outside the limits of joint 6"):
        jog.jog_joints_to_angles(beyond, 50)
    with pytest.raises(RR.InvalidArgumentException, match="Joint index 9"):
        jog.jog_joint_to_angle(9, 0.1, 50)
    with pytest.raises(RR.InvalidArgumentException, match="speed percentage"):
        jog.jog_joints_to_angles(q0, 0)

    # In halt mode the robot refuses to jog: the caller hears about it
    jog.setf_halt_mode()
    target = q0.copy()
    target[0] += np.deg2rad(5)
    with pytest.raises(RR.RobotRaconteurException):
        jog.jog_joints_to_angles(target, 50)
    np.testing.assert_allclose(np.deg2rad(_sim_joint_position(mini_sim)), q0, atol=0.01)

    # In jog mode it moves
    jog.setf_jog_mode()
    jog.jog_joints_to_angles(target, 50)
    np.testing.assert_allclose(np.deg2rad(_sim_joint_position(mini_sim)), target, atol=0.01)


def test_robot_movej_blockly(sim_devices, variable_storage, sandbox, mini_sim):
    """The same through a Blockly procedure, using the PyRI robotics blocks, with the joint position in degrees
    converted by the degrees to radians block"""
    target = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
    util.add_procedure(
        variable_storage,
        "test_movej_blockly",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "test_movej_blockly"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "robot_movej",
                                    "id": "movej",
                                    "fields": {"SPEED": 100, "WAIT": True},
                                    "inputs": {
                                        "JOINT_VECTOR": {
                                            "block": {
                                                "type": "geometry_degrees_to_radians",
                                                "id": "d2r",
                                                "inputs": {
                                                    "VALUE": {
                                                        "block": {
                                                            "type": "lists_create_with",
                                                            "id": "list",
                                                            "extraState": {"itemCount": 6},
                                                            "inputs": {
                                                                f"ADD{i}": {
                                                                    "block": {
                                                                        "type": "math_number",
                                                                        "id": f"j{i}",
                                                                        "fields": {"NUM": v},
                                                                    }
                                                                }
                                                                for i, v in enumerate(target)
                                                            },
                                                        }
                                                    }
                                                },
                                            }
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
    util.run_procedure(sandbox, "test_movej_blockly", timeout=120)
    np.testing.assert_allclose(_sim_joint_position(mini_sim), target, atol=0.5)


def test_program_master(variable_storage, sandbox, program_master):
    """A two step program: each step runs a procedure that appends to a global variable"""
    util.add_global(variable_storage, "program_trace", "string", "")
    for name, letter in (("program_step_a", "a"), ("program_step_b", "b")):
        util.add_procedure(
            variable_storage,
            name,
            "\n".join(
                [
                    f"def {name}():",
                    f'    global_variable_set("program_trace", global_variable_get("program_trace") + "{letter}")',
                ]
            ),
            "pyri",
        )

    program = util.make_program(program_master, [("step_a", "program_step_a"), ("step_b", "program_step_b")])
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
    program_master.load_program("main")
    program_master.clear_step_pointer()
    program_master.run()

    util.wait_for(
        lambda: variable_storage.getf_variable_value("globals", "program_trace").data == "ab",
        timeout=60,
        message="the program did not run both steps",
    )

    flags = RR.RobotRaconteurNode.s.GetConstants("tech.pyri.program_master", program_master)["PyriProgramStateFlags"]
    util.wait_for(
        lambda: program_master.program_state.PeekInValue()[0].program_state_flags & flags["stopped"],
        timeout=30,
        message="the program did not stop",
    )
    time.sleep(1)
    assert variable_storage.getf_variable_value("globals", "program_trace").data == "ab"

    # The state names the step pointer's step
    program_master.setf_step_pointer_by_name("step_b")
    util.wait_for(
        lambda: program_master.program_state.PeekInValue()[0].current_step_name == "step_b",
        timeout=10,
        message="the state doesn't name the current step",
    )


def test_camera_capture(sim_devices, camera_viewer_service):
    """The camera viewer service captures a rendered image from the simulator camera"""
    import cv2

    viewer = camera_viewer_service.get_camera_viewer("camera")
    # The viewer starts the camera's preview stream when it is created, so the first frame takes a moment
    img = util.wait_for(viewer.capture_frame_preview, timeout=30, message="no frame from the camera viewer")
    decoded = cv2.imdecode(np.asarray(img.data, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.ndim == 3
    assert decoded.shape[0] > 100 and decoded.shape[1] > 100
    # A blank or black frame means the simulator did not render the scene
    assert decoded.std() > 5


def test_camera_save_to_globals(sim_devices, variable_storage, camera_viewer_service):
    """A capture with the system state is a bundle: the image, and its state (quiet)"""
    viewer = camera_viewer_service.get_camera_viewer("camera")
    util.wait_for(viewer.capture_frame_preview, timeout=30, message="no frame from the camera viewer")
    viewer.save_to_globals("capture_test", True)
    try:
        image = variable_storage.getf_variable_info("globals", "capture_test")
        state = variable_storage.getf_variable_info("globals", "capture_test_state")
        assert "kind:image" in image.tags and "image_capture:capture_test" in image.tags
        assert "kind:system_state" in state.tags and "display:quiet" in state.tags
        assert {m.name for m in variable_storage.getf_bundle_variables("globals", "capture_test")} == {
            "capture_test",
            "capture_test_state",
        }
        # The image says which camera it came from: the simulator camera's data_header has its device as the source.
        # The state has no source
        source = image.source_info.source
        source_uuid = str(uuid.UUID(bytes=source.uuid[0]["uuid_bytes"].tobytes()))
        camera = sim_devices.getf_device_info("camera").device
        assert source.name == util.SIM_DEVICES["camera"] == camera.name
        assert source_uuid == str(uuid.UUID(bytes=camera.uuid[0]["uuid_bytes"].tobytes()))
        assert state.source_info.source.name == ""
        found = variable_storage.query_variables(json.dumps({"source.name": source.name, "source.uuid": source_uuid}))
        assert [(v.device, v.name) for v in found] == [("globals", "capture_test")]
        # The stored PNG keeps the camera's own data_header (its seqno counts frames from 1), not one the viewer made
        stored = variable_storage.getf_variable_value("globals", "capture_test").data
        assert stored.image_info.data_header.seqno > 0
    finally:
        variable_storage.delete_bundle("globals", "capture_test", True)
    assert "capture_test_state" not in variable_storage.getf_variable_names("globals")


def test_camera_save_sequence(sim_devices, variable_storage, camera_viewer_service):
    """A sequence is saved when the generator closes, as a bundle of capture bundles"""
    viewer = camera_viewer_service.get_camera_viewer("camera")
    util.wait_for(viewer.capture_frame_preview, timeout=30, message="no frame from the camera viewer")

    gen = viewer.save_sequence_to_globals("seq_aborted", True)
    gen.Next()
    gen.Abort()
    assert not [n for n in variable_storage.getf_variable_names("globals") if n.startswith("seq_aborted")]

    gen = viewer.save_sequence_to_globals("seq_test", True)
    for i in range(3):
        assert gen.Next().captured_image_count == i + 1
    gen.Close()
    try:
        members = [m.name for m in variable_storage.getf_bundle_variables("globals", "seq_test")]
        assert members[:2] == ["seq_test_capture_01_image", "seq_test_capture_01_state"]
        assert len(members) == 6
        filt = json.dumps({"device": "globals", "tags": {"$all": ["image_sequence:seq_test", "kind:image"]}})
        assert len(variable_storage.query_variables(filt)) == 3
        image = variable_storage.getf_variable_info("globals", "seq_test_capture_01_image")
        assert image.source_info.source.name == util.SIM_DEVICES["camera"]
    finally:
        variable_storage.delete_bundle("globals", "seq_test", True)
    assert not [n for n in variable_storage.getf_variable_names("globals") if n.startswith("seq_test")]


def _errorname(e):
    return getattr(e, "errorname", "") or ""


def test_configurations(variable_storage):
    """A per-configuration global has a value for each configuration; the current configuration picks it"""
    assert variable_storage.getf_current_configuration() == "default"
    variable_storage.add_configuration("it_sim", "integration test")
    util.add_global(variable_storage, "config_speed", "string", "real")
    variable_storage.setf_variable_per_configuration("globals", "config_speed", True)
    gen = variable_storage.getf_variable_changes('{"device": "globals", "name": "config_speed"}')
    try:
        variable_storage.setf_current_configuration("it_sim")
        info = variable_storage.getf_variable_info("globals", "config_speed")
        assert info.per_configuration and info.configuration == "it_sim"
        with pytest.raises(RR.RobotRaconteurException) as e:
            variable_storage.getf_variable_value("globals", "config_speed")
        assert "VariableConfigurationValueNotFound" in _errorname(e.value)
        variable_storage.setf_variable_value("globals", "config_speed", RR.VarValue("sim", "string"))
        variable_storage.setf_current_configuration("default")
        assert variable_storage.getf_variable_value("globals", "config_speed").data == "real"
        assert variable_storage.getf_variable_value_for_configuration("globals", "config_speed", "it_sim").data == "sim"
        assert variable_storage.getf_variable_configurations("globals", "config_speed") == ["default", "it_sim"]

        change_types = {
            v: k
            for k, v in RR.RobotRaconteurNode.s.GetConstants("tech.pyri.variable_storage", variable_storage)[
                "VariableChangeType"
            ].items()
        }
        got = []
        t = time.monotonic()
        while len(got) < 5 and time.monotonic() - t < 30:
            got.extend((change_types[c.change_type], c.name, c.configuration) for c in gen.Next().changes)
        assert got == [
            ("configuration", "", "it_sim"),
            ("value", "config_speed", "it_sim"),
            ("value", "config_speed", "it_sim"),
            ("configuration", "", "default"),
            ("value", "config_speed", "default"),
        ]
    finally:
        gen.Close()
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_variable("globals", "config_speed")
        variable_storage.delete_configuration("it_sim")
    assert [c.name for c in variable_storage.getf_configurations()] == ["default"]


def test_device_manager_configurations(sim_devices, variable_storage):
    """The robot is in the default configuration: in another one it is not active, and PyRI's services are"""

    def active():
        return {d.nickname for d in sim_devices.getf_active_devices()}

    assert "robot" in active()
    variable_storage.add_configuration("it_other", "integration test")
    try:
        variable_storage.setf_current_configuration("it_other")
        names = active()
        assert "robot" not in names and "camera" not in names
        assert util.DEFAULT_DEVICES <= names
        # The same nickname can be another device in this configuration
        detected = {str(d.device.name): d.device for d in sim_devices.getf_detected_devices()}
        sim_devices.add_device(detected[util.SIM_DEVICES["tool"]], "robot", [])
        assert "robot" in active()
        assert str(sim_devices.getf_device_info("robot").device.name) == util.SIM_DEVICES["tool"]
        sim_devices.remove_device("robot")
        assert "robot" not in active()
    finally:
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_configuration("it_other")
    assert {"robot", "tool", "camera"} <= active()
    assert str(sim_devices.getf_device_info("robot").device.name) == util.SIM_DEVICES["robot"]


def test_devices_states_after_a_quick_configuration_switch(sim_devices, variable_storage):
    """Switching to another configuration and back removes the robot and adds it again, maybe between two of the
    devices states service's refreshes (every second): afterwards the service still reports the robot connected, with
    its state"""
    devices_states = util.connect(util.DEVICES_STATES_URL)

    def robot_state():
        s = devices_states.devices_states.PeekInValue()[0].devices_states.get("robot")
        if s is None:
            return None
        return s.connected, [e.type for e in (s.state or [])]

    def robot_ok():
        s = robot_state()
        return s is not None and s[0] and "com.robotraconteur.robotics.robot.RobotState" in s[1]

    util.wait_for(robot_ok, timeout=30, message="the robot's state is not reported")
    variable_storage.add_configuration("it_quick", "integration test")
    try:
        for i in range(10):
            variable_storage.setf_current_configuration("it_quick")
            time.sleep(0.1 * (i % 4))
            variable_storage.setf_current_configuration("default")
            try:
                util.wait_for(robot_ok, timeout=15, message=f"the robot's state after switch {i}")
            except TimeoutError as e:
                raise AssertionError(f"{e}: devices_states has robot (connected, state types) {robot_state()}")
    finally:
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_configuration("it_quick")


def test_quiet_devices(sim_devices, variable_storage):
    """PyRI's services are tagged pyri.quiet (PyriDeviceInfo.tags) and added with display:quiet; the sim devices are
    not. replace_device keeps the tags of the device's variable"""
    detected = {str(d.device.name): d for d in sim_devices.getf_detected_devices()}
    assert "pyri.quiet" in list(detected["pyri_sandbox"].tags or [])
    assert "pyri.quiet" not in list(detected[util.SIM_DEVICES["robot"]].tags or [])

    for nickname in util.DEFAULT_DEVICES:
        assert "display:quiet" in variable_storage.getf_variable_tags("device_manager", nickname), nickname
    for nickname in util.SIM_DEVICES:
        assert "display:quiet" not in variable_storage.getf_variable_tags("device_manager", nickname), nickname

    variable_storage.update_variable_tags("device_manager", "sandbox", [], ["bundle:it_device_tags"])
    try:
        sim_devices.replace_device(detected["pyri_sandbox"].device, "sandbox", [])
        tags = list(variable_storage.getf_variable_tags("device_manager", "sandbox"))
        assert {"system:active_device", "display:quiet", "bundle:it_device_tags"} <= set(tags)
        assert len(tags) == len(set(tags))
        assert "pyri.quiet" in list(sim_devices.getf_device_info("sandbox").tags)
    finally:
        variable_storage.update_variable_tags("device_manager", "sandbox", ["bundle:it_device_tags"], [])


def test_configuration_refused_while_program_runs(variable_storage, sandbox, program_master):
    """The program master marks a running program with program/program_master_running"""
    variable_storage.add_configuration("it_refused", "integration test")
    util.add_procedure(variable_storage, "program_slow_step", "def program_slow_step():\n    time_wait(4)\n", "pyri")
    program = util.make_program(program_master, [("slow", "program_slow_step")])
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
    try:
        program_master.load_program("main")
        program_master.clear_step_pointer()
        program_master.run()
        util.wait_for(
            lambda: "program_master_running" in variable_storage.getf_variable_names("program"),
            timeout=10,
            message="the program master did not mark the program running",
        )
        with pytest.raises(RR.InvalidOperationException):
            variable_storage.setf_current_configuration("it_refused")
        util.wait_for(
            lambda: "program_master_running" not in variable_storage.getf_variable_names("program"),
            timeout=30,
            message="the program master did not clear the running mark",
        )
        variable_storage.setf_current_configuration("it_refused")
    finally:
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_configuration("it_refused")


def test_variable_storage_starts_with_existing_database(tmp_path, pyri_env):
    """The variable storage service starts on a database that already has variables (as on a second run of
    pyri-core): it opens the database before it registers its robdefs"""
    import subprocess
    import sys

    import RobotRaconteurCompanion as RRC
    from pyri.plugins import robdef as robdef_plugins
    from pyri.variable_storage.storage import VariableStorageDB

    db_file = tmp_path / "existing.db"
    node = RR.RobotRaconteurNode()
    node.Init(1)
    try:
        RRC.RegisterStdRobDefServiceTypes(node)
        robdef_plugins.register_all_plugin_robdefs(node)
        db = VariableStorageDB(f"sqlite:///{db_file}", node=node)
        db.RRServiceObjectInit(None, "")
        db.add_variable3(new_variable_definition(node, None, "globals", "existing", "string", "x"), False)
        db.close()
    finally:
        node.Shutdown()

    # Its own device name: the session's variable storage holds the default one
    info_file = tmp_path / "info.yml"
    info_file.write_text(
        "device:\n  name: pyri_variable_storage_restart_test\n"
        "implemented_types:\n  - com.robotraconteur.device.Device\n  - tech.pyri.variable_storage.VariableStorage\n"
    )
    log = tmp_path / "variable_storage.txt"
    with open(log, "w") as f:
        p = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "pyri.variable_storage",
                f"--db-file={db_file}",
                "--robotraconteur-tcp-port=59951",
                "--robotraconteur-nodename=pyri_variable_storage_restart_test",
                f"--device-info-file={info_file}",
            ],
            stdout=f,
            stderr=subprocess.STDOUT,
            env=pyri_env,
        )
        try:
            time.sleep(8)
            assert p.poll() is None, f"The variable storage exited:\n{log.read_text()}"
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


def _devices_state(name):
    devices_states = util.connect(util.DEVICES_STATES_URL)
    return devices_states.devices_states.PeekInValue()[0].devices_states.get(name)


def _raw_detected(device_manager):
    for d in device_manager.getf_detected_services():
        if d.service_name == util.RAW_SERVICE_NAME and str(d.node.name) == util.RAW_SERVICE_NODE:
            return d
    return None


def test_raw_service_detected(pyri_core, raw_service):
    """A raw service (not a device) is listed with the services, not with the devices"""
    d = util.wait_for(lambda: _raw_detected(pyri_core), timeout=60, message="the raw service was not detected")
    assert d.root_object_type == util.RAW_SERVICE_TYPE
    assert d.device is None
    assert all(
        s.root_object_type != "RobotRaconteurServiceIndex.ServiceIndex" for s in pyri_core.getf_detected_services()
    )
    assert all(x.service_name != util.RAW_SERVICE_NAME for x in pyri_core.getf_detected_devices())
    # The devices are listed with the services too
    services = {(str(s.node.name), s.service_name) for s in pyri_core.getf_detected_services()}
    for x in pyri_core.getf_detected_devices():
        assert (str(x.node.name), x.service_name) in services
    info = pyri_core.getf_detected_service_info(d.node, util.RAW_SERVICE_NAME)
    assert info.root_object_type == util.RAW_SERVICE_TYPE
    with pytest.raises(RR.RobotRaconteurException, match="not found"):
        pyri_core.getf_detected_service_info(d.node, "no_such_service")


def test_add_raw_service(pyri_core, raw_service):
    """add_service adds a raw service by its node and name: it is an active device with no device identifier, and the
    devices states service connects to it"""
    d = util.wait_for(lambda: _raw_detected(pyri_core), timeout=60, message="the raw service was not detected")
    pyri_core.add_service(d.node, util.RAW_SERVICE_NAME, "it_raw", [])
    try:
        active = {a.nickname: a for a in pyri_core.getf_active_devices()}
        assert "it_raw" in active
        assert active["it_raw"].device is None
        assert active["it_raw"].root_object_type == util.RAW_SERVICE_TYPE
        with pytest.raises(RR.RobotRaconteurException, match="already exists"):
            pyri_core.add_service(d.node, util.RAW_SERVICE_NAME, "it_raw", [])

        def connected():
            s = _devices_state("it_raw")
            return s is not None and s.connected and s.ready

        util.wait_for(connected, timeout=60, message="the raw service is not connected")
    finally:
        pyri_core.remove_device("it_raw")
    assert "it_raw" not in {a.nickname for a in pyri_core.getf_active_devices()}


def _same_as_add_device(device_manager, nickname, device_name):
    """The device manager variable of nickname is what add_device makes for the device"""
    detected = {str(x.device.name): x for x in device_manager.getf_detected_devices()}[device_name]
    info = device_manager.getf_device_info(nickname)
    assert str(info.device.name) == device_name
    assert list(info.urls) == list(detected.urls)
    assert info.root_object_type == detected.root_object_type


def test_add_service_of_a_device(sim_devices, variable_storage):
    """A device picked from the services, or added by its URL, is added as a device (as add_device)"""
    gripper = util.SIM_DEVICES["tool"]
    service = next(
        s for s in sim_devices.getf_detected_services() if s.device is not None and str(s.device.name) == gripper
    )
    sim_devices.add_service(service.node, service.service_name, "it_tool_service", [])
    try:
        _same_as_add_device(sim_devices, "it_tool_service", gripper)
        assert variable_storage.getf_variable_info("device_manager", "it_tool_service").per_configuration
    finally:
        sim_devices.remove_device("it_tool_service")

    check = sim_devices.check_service_url(util.SIM_GRIPPER_URL)
    assert check.is_device and check.discovered
    assert str(check.info.device.name) == gripper
    sim_devices.add_service_url(util.SIM_GRIPPER_URL, "it_tool_url", [])
    try:
        # The URLs of discovery, not the URL typed
        _same_as_add_device(sim_devices, "it_tool_url", gripper)
    finally:
        sim_devices.remove_device("it_tool_url")


def test_check_service_url(pyri_core, raw_service):
    check = pyri_core.check_service_url(util.RAW_SERVICE_URL)
    assert not check.is_device and not check.discovered
    assert check.info.root_object_type == util.RAW_SERVICE_TYPE
    assert check.info.service_name == util.RAW_SERVICE_NAME
    assert str(check.info.node.name) == util.RAW_SERVICE_NODE
    assert list(check.info.urls) == [util.RAW_SERVICE_URL]
    warnings = " ".join(check.warnings)
    assert "no nodeid or nodename" in warnings and "localhost" in warnings
    # Nothing was added
    assert all(a.service_name != util.RAW_SERVICE_NAME for a in pyri_core.getf_active_devices())

    check = pyri_core.check_service_url(f"{util.RAW_SERVICE_URL}&nodename={util.RAW_SERVICE_NODE}")
    assert not any("nodeid or nodename" in w for w in check.warnings)


@pytest.mark.parametrize(
    "url, message",
    [
        ("rr+local:///?nodename=pyri_test_raw&service=raw_counter", "only work on the machine"),
        ("http://localhost:52599?service=raw_counter", "unknown URL scheme"),
        ("rr+tcp://localhost:52599", "no service parameter"),
        ("rr+tcp://localhost:1?service=raw_counter", "Could not connect"),
        ("rr+tcp://localhost:52599?service=no_such_service", "Could not connect"),
    ],
)
def test_check_service_url_errors(pyri_core, raw_service, url, message):
    t0 = time.monotonic()
    with pytest.raises(RR.RobotRaconteurException, match=message):
        pyri_core.check_service_url(url)
    assert time.monotonic() - t0 < 15
    with pytest.raises(RR.RobotRaconteurException, match=message):
        pyri_core.add_service_url(url, "it_bad_url", [])
    assert "it_bad_url" not in {a.nickname for a in pyri_core.getf_active_devices()}


def test_add_service_url(pyri_core, raw_service):
    """A raw service added by its URL is stored with that URL, and the devices states service connects to it"""
    pyri_core.add_service_url(util.RAW_SERVICE_URL, "it_raw_url", [])
    try:
        info = pyri_core.getf_device_info("it_raw_url")
        assert info.device is None
        assert list(info.urls) == [util.RAW_SERVICE_URL]
        assert info.root_object_type == util.RAW_SERVICE_TYPE

        def connected():
            s = _devices_state("it_raw_url")
            return s is not None and s.connected

        util.wait_for(connected, timeout=60, message="the raw service added by URL is not connected")
    finally:
        pyri_core.remove_device("it_raw_url")


def test_extended_info_ready_when_connected(sim_devices):
    """Once the devices states service reports a just added device connected, its extended device info is there:
    the WebUI fetches it then and keeps it (the jog panel's joint rows come from its RobotInfo)"""
    robot = util.SIM_DEVICES["robot"]
    detected = {str(d.device.name): d for d in sim_devices.getf_detected_devices()}[robot]
    devices_states = util.connect(util.DEVICES_STATES_URL)
    wire = devices_states.devices_states.Connect()
    sim_devices.add_device(detected.device, "it_robot_fresh", [])
    try:

        def connected():
            if not wire.InValueValid:
                return False
            s = wire.InValue.devices_states.get("it_robot_fresh")
            return s is not None and s.connected

        util.wait_for(connected, timeout=30, message="it_robot_fresh did not connect", interval=0.01)
        infos = devices_states.getf_extended_device_info("it_robot_fresh")
        assert "com.robotraconteur.robotics.robot.RobotInfo" in infos
    finally:
        wire.Close()
        sim_devices.remove_device("it_robot_fresh")
