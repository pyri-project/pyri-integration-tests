"""The PyRI MCP server (pyri-mcp), driven by an MCP client over stdio, as Claude Code runs it, against the real
services. Skipped when pyri-mcp isn't installed."""

import json
from concurrent.futures import ThreadPoolExecutor

import anyio
import numpy as np
import pytest
import RobotRaconteur as RR

import pyri_test_util as util

pytest.importorskip("pyri.mcp")

from mcp import Client, StdioServerParameters  # noqa: E402


def _result(r):
    assert not r.is_error, r.content
    if r.structured_content is not None:
        return r.structured_content.get("result", r.structured_content)
    return json.loads(r.content[0].text)


def _error(r):
    assert r.is_error, r.content
    return r.content[0].text


@pytest.fixture
def mcp_server(pyri_core, pyri_env, tmp_path):
    params = StdioServerParameters(
        command=util.console_script("pyri-mcp"),
        args=["--device-manager-url", util.DEVICE_MANAGER_URL, "--checkout-dir", str(tmp_path / "checkout")],
        env=pyri_env,
        cwd=str(tmp_path),
    )
    return params


def _run(mcp_server, fn):
    async def main():
        async with Client(mcp_server, read_timeout_seconds=60) as client:
            await fn(client)

    # In a thread of its own: with the browser tests, pytest-playwright's sync API keeps an asyncio loop running in
    # this thread, and anyio.run refuses to start another
    with ThreadPoolExecutor(1) as pool:
        pool.submit(anyio.run, main).result()


def test_mcp_tools(mcp_server):
    async def check(client):
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {
            "list_procedures",
            "list_globals",
            "list_sandbox_functions",
            "read_procedure",
            "write_procedure",
            "release_procedure",
            "run_procedure",
            "list_user_modules",
            "read_user_module",
            "create_user_module",
            "write_user_module",
            "release_user_module",
            "rename_user_module",
            "delete_user_module",
        } <= tools

        functions = _result(await client.call_tool("list_sandbox_functions", {"query": "global_variable_add"}))
        assert "global_variable_add" in [f["name"] for f in functions]

    _run(mcp_server, check)


def test_mcp_procedure_checkout(mcp_server, variable_storage, sandbox):
    """Create a procedure through the MCP server, run it in the sandbox, then edit it while it changes in PyRI"""
    name = "mcp_test_hello"

    async def check(client):
        r = _result(await client.call_tool("read_procedure", {"name": name}))
        assert r["new"] is True
        with open(r["path"], "w") as f:
            f.write(f"def {name}():\n    print('hello from mcp')\n")
        assert _result(await client.call_tool("write_procedure", {"name": name}))["result"] == "created"

        [p] = [p for p in _result(await client.call_tool("list_procedures", {})) if p["name"] == name]
        assert p["kind"] == "pyri"
        assert p["tags"] == ["procedure:pyri"]
        assert p["uid"] == variable_storage.getf_variable_info("procedure", name).uid
        assert p["checkout"]["local_changes"] is False

        res = await anyio.to_thread.run_sync(lambda: util.run_procedure(sandbox, name))
        assert "hello from mcp" in "\n".join(res.printed)

        # Someone else edits it in PyRI: the write is refused, and goes through with force
        await anyio.to_thread.run_sync(
            lambda: variable_storage.setf_variable_value(
                "procedure", name, RR.VarValue(f"def {name}():\n    print('theirs')\n", "string")
            )
        )
        with open(r["path"], "w") as f:
            f.write(f"def {name}():\n    print('mine')\n")
        assert "changed in PyRI since it was checked out" in _error(
            await client.call_tool("write_procedure", {"name": name})
        )
        assert "not written" in _error(await client.call_tool("release_procedure", {"name": name}))
        assert _result(await client.call_tool("write_procedure", {"name": name, "force": True}))["result"] == "written"
        assert variable_storage.getf_variable_value("procedure", name).data == f"def {name}():\n    print('mine')\n"

        # Renamed in PyRI: the write says the new name instead of creating the old one again
        await anyio.to_thread.run_sync(lambda: variable_storage.rename_variable("procedure", name, name + "_renamed"))
        with open(r["path"], "w") as f:
            f.write(f"def {name}():\n    print('mine again')\n")
        assert f"renamed in PyRI to {name}_renamed" in _error(await client.call_tool("write_procedure", {"name": name}))
        assert name not in variable_storage.getf_variable_names("procedure")
        # Renamed back, it is the same procedure, but the renames changed it (updated_on): a conflict, then force
        await anyio.to_thread.run_sync(lambda: variable_storage.rename_variable("procedure", name + "_renamed", name))
        assert "changed in PyRI since it was checked out" in _error(
            await client.call_tool("write_procedure", {"name": name})
        )
        assert _result(await client.call_tool("write_procedure", {"name": name, "force": True}))["result"] == "written"

        # A syntax error is refused before anything is written
        with open(r["path"], "w") as f:
            f.write(f"def {name}(:\n")
        assert "line 1" in _error(await client.call_tool("write_procedure", {"name": name}))

        assert _result(await client.call_tool("release_procedure", {"name": name, "discard": True}))["released"]

    try:
        _run(mcp_server, check)
    finally:
        try:
            variable_storage.delete_variable("procedure", name)
        except Exception:
            pass
        try:
            variable_storage.delete_variable("procedure", name + "_renamed")
        except Exception:
            pass


def test_mcp_globals(mcp_server, variable_storage):
    util.add_global(variable_storage, "mcp_test_pose", "double[]", np.zeros(6), tags=["kind:joint_pose"])

    async def check(client):
        globals_ = _result(await client.call_tool("list_globals", {"filter": {"tags": "kind:joint_pose"}}))
        [g] = [g for g in globals_ if g["name"] == "mcp_test_pose"]
        assert g["datatype"] == "double[]"
        assert "kind:joint_pose" in g["tags"]
        assert g["updated_on"].endswith("Z")
        assert g["uid"] == variable_storage.getf_variable_info("globals", "mcp_test_pose").uid

    try:
        _run(mcp_server, check)
    finally:
        variable_storage.delete_variable("globals", "mcp_test_pose")


UM_NAME = "mcp_um_test"

UM_SRC = """\"\"\"Written through the MCP server\"\"\"

from pyri.user_module import procedure, sandbox_function
from pyri.sandbox_functions.sandbox_functions import proc_result_set


@sandbox_function
def mcp_um_double(x):
    \"\"\"Twice x\"\"\"
    return x * 2


@procedure
def greet(n: int, loud: bool):
    \"\"\"Print a greeting\"\"\"
    print(f"hello {mcp_um_double(n)}" + ("!" if loud else ""))
    proc_result_set("GREETED")
"""


def test_mcp_user_module_checkout(mcp_server, variable_storage, sandbox):
    """Create a user module through the MCP server, run its procedure, break it and see the diagnostics, then rename
    and delete it"""

    async def check(client):
        r = _result(await client.call_tool("create_user_module", {"name": UM_NAME, "doc": "MCP test module"}))
        assert r["path"].endswith(f"user_modules/{UM_NAME}.py")
        info = variable_storage.getf_variable_info("user_module", UM_NAME)
        assert list(info.tags) == ["user_module:python"]
        assert r["uid"] == info.uid
        assert not [d for d in r["diagnostics"] if UM_NAME in d["text"]]

        with open(r["path"], "w") as f:
            f.write(UM_SRC)
        w = _result(await client.call_tool("write_user_module", {"name": UM_NAME}))
        assert w["result"] == "written"
        assert not [d for d in w["diagnostics"] if UM_NAME in d["text"]], w["diagnostics"]
        assert variable_storage.getf_variable_value("user_module", UM_NAME).data == UM_SRC

        [m] = [m for m in _result(await client.call_tool("list_user_modules", {})) if m["name"] == UM_NAME]
        assert m["procedures"] == [f"{UM_NAME}.greet"]
        assert m["diagnostics"] == []
        assert m["checkout"]["local_changes"] is False

        [p] = [p for p in _result(await client.call_tool("list_procedures", {})) if p["name"] == f"{UM_NAME}.greet"]
        assert p["kind"] == "module" and p["module"] == UM_NAME and p["read_only"] is True
        assert p["parameters"] == [{"name": "n", "type": "int"}, {"name": "loud", "type": "bool"}]
        assert p["doc"] == "Print a greeting"

        fs = _result(await client.call_tool("list_sandbox_functions", {"query": "mcp_um_double"}))
        assert [f["name"] for f in fs] == ["mcp_um_double"]
        assert fs[0]["summary"] == "Twice x"

        res = _result(await client.call_tool("run_procedure", {"name": f"{UM_NAME}.greet", "params": [21, True]}))
        assert res["status"] == "success", json.dumps(res)
        assert res["printed"] == ["hello 42!"]
        assert res["result_code"] == "GREETED"

        # A module that fails to load: the write still goes through, and the diagnostics say why
        with open(r["path"], "w") as f:
            f.write(UM_SRC + "\nraise RuntimeError('mcp module is broken')\n")
        w = _result(await client.call_tool("write_user_module", {"name": UM_NAME}))
        assert w["result"] == "written"
        [d] = [d for d in w["diagnostics"] if UM_NAME in d["text"]]
        assert d["message"] == f'User module "{UM_NAME}" failed to load: RuntimeError: mcp module is broken'
        # On the raise, the last line of the file
        broken_src = UM_SRC + "\nraise RuntimeError('mcp module is broken')\n"
        assert (d["source_type"], d["source_name"]) == ("user_module", UM_NAME)
        assert d["line"] == len(broken_src.splitlines())
        [m] = [m for m in _result(await client.call_tool("list_user_modules", {})) if m["name"] == UM_NAME]
        assert m["diagnostics"] == [d]
        assert m["procedures"] == []
        res = _result(await client.call_tool("run_procedure", {"name": f"{UM_NAME}.greet", "params": [1, False]}))
        assert res["status"] == "failed"
        assert "greet" in res["error"]

        # A syntax error is refused before anything is written
        with open(r["path"], "w") as f:
            f.write("def broken(:\n")
        assert "line 1" in _error(await client.call_tool("write_user_module", {"name": UM_NAME}))
        assert "not written" in _error(await client.call_tool("release_user_module", {"name": UM_NAME}))

        # Someone else edits it in PyRI: the write is refused
        await anyio.to_thread.run_sync(
            lambda: variable_storage.setf_variable_value("user_module", UM_NAME, RR.VarValue(UM_SRC, "string"))
        )
        with open(r["path"], "w") as f:
            f.write(UM_SRC + "# mine\n")
        assert "changed in PyRI since it was checked out" in _error(
            await client.call_tool("write_user_module", {"name": UM_NAME})
        )
        r = _result(await client.call_tool("read_user_module", {"name": UM_NAME, "overwrite_local": True}))
        with open(r["path"]) as f:
            assert f.read() == UM_SRC

        # Rename: the checkout follows, and the module procedure has the new name
        new_name = UM_NAME + "_renamed"
        rn = _result(await client.call_tool("rename_user_module", {"name": UM_NAME, "new_name": new_name}))
        assert rn["renamed"] is True and rn["path"].endswith(f"{new_name}.py")
        assert variable_storage.getf_variable_info("user_module", new_name).uid == info.uid
        with open(rn["path"], "w") as f:
            f.write(UM_SRC + "# edited after the rename\n")
        assert _result(await client.call_tool("write_user_module", {"name": new_name}))["result"] == "written"
        res = _result(await client.call_tool("run_procedure", {"name": f"{new_name}.greet", "params": ["2", "false"]}))
        assert res["printed"] == ["hello 4"], res

        d = _result(await client.call_tool("delete_user_module", {"name": new_name}))
        assert d["deleted"] is True
        assert new_name not in variable_storage.getf_variable_names("user_module")
        assert not [m for m in _result(await client.call_tool("list_user_modules", {})) if m["name"] == new_name]

    try:
        _run(mcp_server, check)
    finally:
        for n in (UM_NAME, UM_NAME + "_renamed"):
            try:
                variable_storage.delete_variable("user_module", n)
            except Exception:
                pass


def test_mcp_run_procedure(mcp_server, variable_storage):
    """run_procedure: a stored procedure's output and result, a failure's traceback, a timeout, and a missing one"""
    util.add_procedure(
        variable_storage,
        "mcp_run_ok",
        "def mcp_run_ok(a, b):\n    print('args ' + a + ' ' + b)\n    proc_result_set('DONE')\n",
        "pyri",
    )
    util.add_procedure(
        variable_storage,
        "mcp_run_fails",
        "def mcp_run_fails():\n    print('before the failure')\n    raise ValueError('mcp run failed')\n",
        "pyri",
    )
    # The sandbox stops a procedure when it calls a function, so the loop calls one
    util.add_procedure(
        variable_storage,
        "mcp_run_forever",
        "def tick():\n    pass\ndef mcp_run_forever():\n    while True:\n        tick()\n",
        "pyri",
    )

    async def check(client):
        res = _result(await client.call_tool("run_procedure", {"name": "mcp_run_ok", "params": ["x", 2]}))
        assert res["status"] == "success", json.dumps(res)
        assert res["printed"] == ["args x 2"]
        assert res["result_code"] == "DONE"
        assert res["error"] is None
        ok_run = res["run_number"]
        assert ok_run > 0

        res = _result(await client.call_tool("run_procedure", {"name": "mcp_run_fails"}))
        assert res["status"] == "failed"
        assert "mcp run failed" in res["error"]
        assert "Traceback" in res["error"]
        assert res["printed"] == ["before the failure"]
        # Its own run: the output of other runs is left out
        assert res["run_number"] == ok_run + 1

        res = _result(await client.call_tool("run_procedure", {"name": "mcp_run_forever", "timeout": 3}))
        assert res["status"] == "timeout", json.dumps(res)
        assert "didn't finish in 3 s and was stopped" in res["error"]

        # The sandbox is free again
        res = _result(await client.call_tool("run_procedure", {"name": "mcp_run_ok", "params": ["y", "z"]}))
        assert res["status"] == "success", json.dumps(res)

        res = _result(await client.call_tool("run_procedure", {"name": "mcp_run_missing"}))
        assert res["status"] == "failed"
        assert res["error"]
        # It never started: no run
        assert res["run_number"] is None

        assert "Invalid procedure name" in _error(await client.call_tool("run_procedure", {"name": "a b"}))

    try:
        _run(mcp_server, check)
    finally:
        for n in ("mcp_run_ok", "mcp_run_fails", "mcp_run_forever"):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass


MAIN_PROGRAM_FILE = """\
steps:
  - name: first
    procedure: mcp_prog_a
    next:
      - {result: DEFAULT, op: next}
  - name: second
    procedure: mcp_prog_b
    args: [x]
    next:
      - {result: DEFAULT, op: stop}
"""


def _delete_main(variable_storage):
    try:
        variable_storage.delete_variable("program", "main")
    except Exception:
        pass


def test_mcp_main_program(mcp_server, variable_storage, program_master):
    """Create the main program through the MCP server, run it and step it, edit it (the steps keep their UUIDs), and
    see its output"""
    util.add_global(variable_storage, "mcp_prog_trace", "string", "")
    util.add_procedure(
        variable_storage,
        "mcp_prog_a",
        "def mcp_prog_a():\n    print('step a ran')\n"
        '    global_variable_set("mcp_prog_trace", global_variable_get("mcp_prog_trace") + "a")\n',
        "pyri",
    )
    util.add_procedure(
        variable_storage,
        "mcp_prog_b",
        "def mcp_prog_b(arg):\n    print('step b ran with ' + arg)\n"
        '    global_variable_set("mcp_prog_trace", global_variable_get("mcp_prog_trace") + "b")\n',
        "pyri",
    )
    util.add_procedure(
        variable_storage, "mcp_prog_fail", "def mcp_prog_fail():\n    raise ValueError('mcp step failed')\n", "pyri"
    )
    # The program master's active program stays main (its default, and what the other tests load)
    _delete_main(variable_storage)

    def trace():
        return variable_storage.getf_variable_value("globals", "mcp_prog_trace").data

    def reset_trace():
        variable_storage.setf_variable_value("globals", "mcp_prog_trace", RR.VarValue("", "string"))

    async def wait_stopped(client, timeout=60):
        t_end = anyio.current_time() + timeout
        while True:
            s = _result(await client.call_tool("get_program_state", {}))
            if not s["running"] and not s["stepping"]:
                return s
            assert anyio.current_time() < t_end, s
            await anyio.sleep(0.2)

    async def check(client):
        s = _result(await client.call_tool("get_program_state", {}))
        assert s["steps"] is None

        r = _result(await client.call_tool("read_program", {}))
        assert r["new"] is True and r["path"].endswith("programs/main.yaml")
        with open(r["path"], "w") as f:
            f.write(MAIN_PROGRAM_FILE.replace("mcp_prog_b", "mcp_prog_missing"))
        w = _result(await client.call_tool("write_program", {}))
        assert w["result"] == "created", w
        assert any("mcp_prog_missing" in x for x in w["warnings"])
        info = variable_storage.getf_variable_info("program", "main")
        assert info.datatype == "tech.pyri.program_master.PyriProgram" and list(info.tags) == ["system:program"]

        with open(r["path"], "w") as f:
            f.write(MAIN_PROGRAM_FILE)
        w = _result(await client.call_tool("write_program", {}))
        assert w["result"] == "written" and w["reloaded"] is True and "warnings" not in w, w
        stored = variable_storage.getf_variable_value("program", "main").data
        assert [s.step_name for s in stored.steps] == ["first", "second"]
        assert list(stored.steps[1].procedure_args) == ["x"]
        ids = {s.step_name: s.step_id[0]["uuid_bytes"].tobytes() for s in stored.steps}

        # Run it: both steps, and their output
        await anyio.to_thread.run_sync(reset_trace)
        _result(await client.call_tool("get_output", {}))
        _result(await client.call_tool("clear_step_pointer", {}))
        _result(await client.call_tool("run_program", {}))
        s = await wait_stopped(client)
        assert "error" not in s["flags"], s
        assert await anyio.to_thread.run_sync(trace) == "ab"
        out = _result(await client.call_tool("get_output", {}))
        texts = [e["text"] for e in out["entries"]]
        assert "step a ran" in texts and "step b ran with x" in texts, texts

        # Step: one step at a time
        await anyio.to_thread.run_sync(reset_trace)
        _result(await client.call_tool("set_step_pointer", {"step": "second"}))
        assert _result(await client.call_tool("get_program_state", {}))["current_step"] == "second"
        _result(await client.call_tool("step_program", {}))
        await wait_stopped(client)
        assert await anyio.to_thread.run_sync(trace) == "b"

        # Edit: a new step that the first one jumps to, and a failing one. The old steps keep their UUIDs
        r = _result(await client.call_tool("read_program", {}))
        with open(r["path"]) as f:
            assert f.read() == MAIN_PROGRAM_FILE
        with open(r["path"], "w") as f:
            f.write(
                MAIN_PROGRAM_FILE.replace("{result: DEFAULT, op: next}", "{result: DEFAULT, op: jump, target: fails}")
                + "  - name: fails\n    procedure: mcp_prog_fail\n"
            )
        assert _result(await client.call_tool("write_program", {}))["result"] == "written"
        stored = variable_storage.getf_variable_value("program", "main").data
        assert {s.step_name: s.step_id[0]["uuid_bytes"].tobytes() for s in stored.steps if s.step_name in ids} == ids
        fails_id = stored.steps[2].step_id[0]["uuid_bytes"].tobytes()
        assert stored.steps[0].next[0].op_code == 3
        assert stored.steps[0].next[0].jump_target[0]["uuid_bytes"].tobytes() == fails_id

        await anyio.to_thread.run_sync(reset_trace)
        _result(await client.call_tool("clear_step_pointer", {}))
        _result(await client.call_tool("run_program", {}))
        s = await wait_stopped(client)
        assert "error" in s["flags"], s
        assert await anyio.to_thread.run_sync(trace) == "a"
        out = _result(await client.call_tool("get_output", {}))
        assert any("mcp step failed" in e["text"] and e["type"] == "error" for e in out["entries"]), out
        s = _result(await client.call_tool("clear_program_errors", {}))
        assert "error" not in s["flags"]

        # Someone saves the program in the WebUI: the write is refused
        await anyio.to_thread.run_sync(
            lambda: variable_storage.setf_variable_value(
                "program",
                "main",
                RR.VarValue(
                    util.make_program(program_master, [("only", "mcp_prog_a")]), "tech.pyri.program_master.PyriProgram"
                ),
            )
        )
        with open(r["path"], "a") as f:
            f.write("  - name: extra\n    procedure: mcp_prog_a\n")
        assert "changed in PyRI" in _error(await client.call_tool("write_program", {}))
        r = _result(await client.call_tool("read_program", {"overwrite_local": True}))
        with open(r["path"]) as f:
            assert (
                f.read()
                == "steps:\n  - name: only\n    procedure: mcp_prog_a\n    next:\n      - {result: DEFAULT, op: stop}\n"
            )
        assert _result(await client.call_tool("release_program", {}))["released"]

    try:
        _run(mcp_server, check)
    finally:
        _delete_main(variable_storage)
        for n in ("mcp_prog_a", "mcp_prog_b", "mcp_prog_fail"):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass
        variable_storage.delete_variable("globals", "mcp_prog_trace")


def test_mcp_stop_all(mcp_server, variable_storage, program_master):
    """stop_all stops a procedure that runs for ever, and the main program that runs it"""
    util.add_procedure(
        variable_storage,
        "mcp_stop_forever",
        "def mcp_stop_forever():\n    print('looping')\n    while True:\n        time_wait(0.1)\n",
        "pyri",
    )
    _delete_main(variable_storage)
    program = util.make_program(program_master, [("loop", "mcp_stop_forever")])
    persistence, _ = util._var_consts(variable_storage)
    variable_storage.add_variable3(
        util.new_variable_definition(
            RR.RobotRaconteurNode.s,
            variable_storage,
            "program",
            "main",
            "tech.pyri.program_master.PyriProgram",
            RR.VarValue(program, "tech.pyri.program_master.PyriProgram"),
            ["system:program"],
            persistence=persistence["const"],
        ),
        True,
    )
    program_master.load_program("main")

    async def check(client):
        _result(await client.call_tool("clear_step_pointer", {}))
        s = _result(await client.call_tool("run_program", {}))
        assert s["running"], s
        t_end = anyio.current_time() + 30
        while not any(e["text"] == "looping" for e in _result(await client.call_tool("get_output", {}))["entries"]):
            assert anyio.current_time() < t_end
            await anyio.sleep(0.2)

        assert _result(await client.call_tool("stop_all", {}))["stopped"]
        t_end = anyio.current_time() + 30
        while _result(await client.call_tool("get_program_state", {}))["running"]:
            assert anyio.current_time() < t_end, "the main program didn't stop"
            await anyio.sleep(0.2)
        # stop_all with nothing running does nothing
        assert _result(await client.call_tool("stop_all", {}))["stopped"]
        _result(await client.call_tool("clear_program_errors", {}))

    try:
        _run(mcp_server, check)
    finally:
        _delete_main(variable_storage)
        variable_storage.delete_variable("procedure", "mcp_stop_forever")


def test_mcp_read_only(pyri_core, pyri_env, tmp_path):
    """--read-only leaves out the tools that change PyRI; --allow-run adds the run tools back"""
    reads = {"list_procedures", "read_procedure", "read_program", "get_program_state", "get_output"}
    stops = {"stop_all", "stop_program", "pause_program"}
    runs = {"run_procedure", "run_program", "step_program"}
    writes = {"write_procedure", "write_program", "write_user_module", "set_step_pointer", "clear_program_errors"}
    for flags, expected, absent in (
        (["--read-only"], reads | stops, runs | writes),
        (["--read-only", "--allow-run"], reads | stops | runs, writes),
    ):
        params = StdioServerParameters(
            command=util.console_script("pyri-mcp"),
            args=["--device-manager-url", util.DEVICE_MANAGER_URL, "--checkout-dir", str(tmp_path / "c"), *flags],
            env=pyri_env,
            cwd=str(tmp_path),
        )

        async def check(client, expected=expected, absent=absent):
            tools = {t.name for t in (await client.list_tools()).tools}
            assert expected <= tools and not (absent & tools), tools

        _run(params, check)


def test_mcp_globals_values_bundles_tags(mcp_server, variable_storage):
    """get_global, set_global (also for a configuration), bundles and quiet members, and tags"""
    util.add_global(variable_storage, "mcp_g_pose", "double[]", np.array([0.1, 0.2]), tags=["kind:joint_pose"])
    util.add_global(variable_storage, "mcp_g_name", "string", "before")
    util.add_global(variable_storage, "mcp_g_cap", "string", "image", tags=["bundle:mcp_g_bundle=1"])
    util.add_global(
        variable_storage, "mcp_g_cap_state", "string", "state", tags=["bundle:mcp_g_bundle=2", "display:quiet"]
    )
    variable_storage.add_configuration("mcp_it", "integration test")

    async def check(client):
        g = _result(await client.call_tool("get_global", {"name": "mcp_g_pose"}))
        assert g["value"] == [0.1, 0.2] and g["datatype"] == "double[]"
        s = _result(
            await client.call_tool(
                "set_global", {"name": "mcp_g_pose", "value": [1, 2.5], "expected_updated_on": g["updated_on"]}
            )
        )
        assert s["set"] and s["updated_on"] != g["updated_on"]
        assert list(variable_storage.getf_variable_value("globals", "mcp_g_pose").data) == [1.0, 2.5]
        assert "changed since" in _error(
            await client.call_tool(
                "set_global", {"name": "mcp_g_pose", "value": [3, 4], "expected_updated_on": g["updated_on"]}
            )
        )
        _result(await client.call_tool("set_global", {"name": "mcp_g_name", "value": "after"}))
        assert variable_storage.getf_variable_value("globals", "mcp_g_name").data == "after"
        assert "Not a valid double[]" in _error(
            await client.call_tool("set_global", {"name": "mcp_g_pose", "value": "a b"})
        )

        # Per configuration
        await anyio.to_thread.run_sync(
            lambda: variable_storage.setf_variable_per_configuration("globals", "mcp_g_name", True)
        )
        assert "VariableConfigurationValueNotFound" in _error(
            await client.call_tool("get_global", {"name": "mcp_g_name", "configuration": "mcp_it"})
        )
        _result(await client.call_tool("set_global", {"name": "mcp_g_name", "value": "it", "configuration": "mcp_it"}))
        g = _result(await client.call_tool("get_global", {"name": "mcp_g_name", "configuration": "mcp_it"}))
        assert g["value"] == "it" and sorted(g["configurations_with_value"]) == ["default", "mcp_it"]
        assert _result(await client.call_tool("get_global", {"name": "mcp_g_name"}))["value"] == "after"
        configs = _result(await client.call_tool("list_configurations", {}))
        assert {c["name"]: c["is_current"] for c in configs}["default"] is True

        # Bundles: the quiet state is only in the bundle, unless show_quiet
        gs = {g["name"]: g for g in _result(await client.call_tool("list_globals", {}))}
        assert gs["mcp_g_bundle"]["kind"] == "bundle"
        assert [(m["name"], m["key"]) for m in gs["mcp_g_bundle"]["members"]] == [
            ("mcp_g_cap", "1"),
            ("mcp_g_cap_state", "2"),
        ]
        assert "mcp_g_cap_state" not in gs and "mcp_g_cap" in gs
        gs = {g["name"]: g for g in _result(await client.call_tool("list_globals", {"show_quiet": True}))}
        assert gs["mcp_g_cap_state"]["quiet"] is True
        assert {"name": "mcp_g_bundle", "count": 2} in _result(await client.call_tool("list_bundles", {}))
        b = _result(await client.call_tool("get_bundle", {"name": "mcp_g_bundle"}))
        assert [m["name"] for m in b["members"]] == ["mcp_g_cap", "mcp_g_cap_state"]

        # Tags
        cats = {c["category"]: c for c in _result(await client.call_tool("list_tags", {}))["categories"]}
        assert cats["bundle"]["open_names"] is True
        assert "joint_pose" in [
            d["name"] for d in _result(await client.call_tool("list_tags", {"category": "kind"}))["definitions"]
        ]
        err = _error(await client.call_tool("update_tags", {"name": "mcp_g_pose", "add": ["kind:mcp_test_kind"]}))
        assert "VariableTagNotDefined" in err and "define_tag" in err
        _result(await client.call_tool("define_tag", {"category": "kind", "name": "mcp_test_kind", "doc": "test"}))
        t = _result(
            await client.call_tool(
                "update_tags", {"name": "mcp_g_pose", "add": ["kind:mcp_test_kind"], "remove": ["kind:joint_pose"]}
            )
        )
        assert t["tags"] == ["kind:mcp_test_kind"]

    try:
        _run(mcp_server, check)
    finally:
        for n in ("mcp_g_pose", "mcp_g_name", "mcp_g_cap", "mcp_g_cap_state"):
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass
        variable_storage.delete_configuration("mcp_it")
        try:
            variable_storage.delete_tag_definition("kind", "mcp_test_kind")
        except Exception:
            pass


def test_mcp_devices_and_configuration(mcp_server, sim_devices, variable_storage, program_master):
    """list_devices, get_device_info, set_current_configuration (refused while the program runs)"""
    variable_storage.add_configuration("mcp_cfg", "integration test")

    async def check(client):
        devices = {d["nickname"]: d for d in _result(await client.call_tool("list_devices", {}))}
        assert devices["robot"]["device"] == util.SIM_DEVICES["robot"]
        assert devices["robot"]["status"] == "ready"
        assert "variable_storage" not in devices
        devices = {d["nickname"]: d for d in _result(await client.call_tool("list_devices", {"show_quiet": True}))}
        assert devices["variable_storage"]["quiet"] is True
        info = _result(await client.call_tool("get_device_info", {"nickname": "robot"}))
        assert info["device_info"]["device"]["name"] == util.SIM_DEVICES["robot"]
        assert "standard_device_info" in info

        c = _result(await client.call_tool("set_current_configuration", {"name": "mcp_cfg"}))
        assert c["current_configuration"] == "mcp_cfg"
        assert variable_storage.getf_current_configuration() == "mcp_cfg"
        _result(await client.call_tool("set_current_configuration", {"name": "default"}))
        assert variable_storage.getf_current_configuration() == "default"

    try:
        _run(mcp_server, check)
    finally:
        variable_storage.setf_current_configuration("default")
        variable_storage.delete_configuration("mcp_cfg")


def test_mcp_copy_delete_procedure(mcp_server, variable_storage):
    util.add_procedure(variable_storage, "mcp_copy_src", "def mcp_copy_src():\n    print('src')\n", "pyri")

    async def check(client):
        r = _result(await client.call_tool("copy_procedure", {"name": "mcp_copy_src", "new_name": "mcp_copy_dst"}))
        assert r["kind"] == "pyri"
        assert variable_storage.getf_variable_value("procedure", "mcp_copy_dst").data == (
            "def mcp_copy_dst():\n    print('src')\n"
        )
        res = _result(await client.call_tool("run_procedure", {"name": "mcp_copy_dst"}))
        assert res["printed"] == ["src"], res
        for n in ("mcp_copy_src", "mcp_copy_dst"):
            assert _result(await client.call_tool("delete_procedure", {"name": n}))["deleted"]
        assert "mcp_copy_dst" not in variable_storage.getf_variable_names("procedure")

    try:
        _run(mcp_server, check)
    finally:
        for n in ("mcp_copy_src", "mcp_copy_dst"):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass


def test_mcp_blockly_procedure(mcp_server, variable_storage):
    """A Blockly procedure through the MCP server: a new one written as a tree, run, its Python, a problem reported
    at its tree path, a change made in PyRI meanwhile, and the block catalog"""

    async def check(client):
        r = _result(await client.call_tool("read_procedure", {"name": "mcp_bly", "kind": "blockly"}))
        assert r["new"] and r["kind"] == "blockly"
        path = r["path"]
        with open(path) as f:
            text = f.read()
        body = (
            "body:\n"
            "  - text_print: {TEXT: {text: {TEXT: hello blockly}}}\n"
            "  - proc_result_set: {VALUE: {text: {TEXT: BLY_DONE}}}\n"
        )
        with open(path, "w") as f:
            f.write(text.replace("body: []\n", body))
        w = _result(await client.call_tool("write_procedure", {"name": "mcp_bly"}))
        assert w["result"] == "created", json.dumps(w)
        assert "procedure:blockly" in variable_storage.getf_variable_info("procedure", "mcp_bly").tags

        res = _result(await client.call_tool("run_procedure", {"name": "mcp_bly"}))
        assert res["status"] == "success", json.dumps(res)
        assert res["printed"] == ["hello blockly"]
        assert res["result_code"] == "BLY_DONE"

        py = _result(await client.call_tool("blockly_python", {"name": "mcp_bly"}))
        assert "def mcp_bly(" in py["python"] and py["problems"] == []

        # An unknown block: refused, named by its place in the tree
        with open(path) as f:
            good = f.read()
        with open(path, "w") as f:
            f.write(good + "  - no_such_block: {}\n")
        err = _error(await client.call_tool("write_procedure", {"name": "mcp_bly"}))
        assert "body[2].no_such_block" in err, err
        with open(path, "w") as f:
            f.write(good)

        # Changed in PyRI (as the WebUI would): the checkout's write is refused until it's read again
        doc = json.loads(variable_storage.getf_variable_value("procedure", "mcp_bly").data)
        await anyio.to_thread.run_sync(
            lambda: variable_storage.setf_variable_value("procedure", "mcp_bly", RR.VarValue(json.dumps(doc), "string"))
        )
        with open(path, "w") as f:
            f.write(good.replace("hello blockly", "hello again"))
        err = _error(await client.call_tool("write_procedure", {"name": "mcp_bly"}))
        assert "changed in PyRI since it was checked out" in err, err
        _result(await client.call_tool("read_procedure", {"name": "mcp_bly", "overwrite_local": True}))
        with open(path) as f:
            assert "hello blockly" in f.read()

        cat = _result(await client.call_tool("blockly_block_catalog", {"query": "procedure result"}))
        types = [b["type"] for b in cat]
        assert "proc_result_set" in types
        assert _result(await client.call_tool("release_procedure", {"name": "mcp_bly"}))["released"]

    try:
        _run(mcp_server, check)
    finally:
        try:
            variable_storage.delete_variable("procedure", "mcp_bly")
        except Exception:
            pass


def _run_with(mcp_server, fn, **client_args):
    async def main():
        async with Client(mcp_server, read_timeout_seconds=60, **client_args) as client:
            await fn(client)

    with ThreadPoolExecutor(1) as pool:
        pool.submit(anyio.run, main).result()


@pytest.mark.filterwarnings("ignore:resources/.*subscribe is removed")
def test_mcp_resources(mcp_server, variable_storage):
    """The procedure and global resources, and their change notifications: with resources/subscribe (the earlier
    protocol versions, as most clients use) and with subscriptions/listen"""
    from mcp.types import ResourceUpdatedNotification

    util.add_global(variable_storage, "mcp_res_speed", "double", 1.5)
    util.add_procedure(variable_storage, "mcp_res_proc", "def mcp_res_proc():\n    print('one')\n", "pyri")

    def set_speed(v):
        variable_storage.setf_variable_value("globals", "mcp_res_speed", RR.VarValue(v, "double"))

    got = []

    async def handler(msg):
        if isinstance(msg, ResourceUpdatedNotification):
            got.append(str(msg.params.uri))

    async def legacy(client):
        r = await client.read_resource("pyri://procedures/mcp_res_proc.py")
        assert r.contents[0].text == "def mcp_res_proc():\n    print('one')\n"
        r = await client.read_resource("pyri://globals/mcp_res_speed.json")
        assert json.loads(r.contents[0].text)["value"] == [1.5]

        await client.subscribe_resource("pyri://globals/mcp_res_speed.json")
        # The watcher starts with the first subscription: change the value until the notification comes
        with anyio.fail_after(30):
            v = 2.0
            while not got:
                await anyio.to_thread.run_sync(set_speed, v)
                v += 1
                await anyio.sleep(0.5)
        assert set(got) == {"pyri://globals/mcp_res_speed.json"}
        r = await client.read_resource("pyri://globals/mcp_res_speed.json")
        assert json.loads(r.contents[0].text)["value"][0] >= 2.0

    async def listen(client):
        async with client.listen(resource_subscriptions=["pyri://procedures/mcp_res_proc.py"]) as sub:
            with anyio.fail_after(30):
                n = 0
                while True:
                    n += 1
                    src = f"def mcp_res_proc():\n    print('{n}')\n"
                    await anyio.to_thread.run_sync(
                        lambda: variable_storage.setf_variable_value(
                            "procedure", "mcp_res_proc", RR.VarValue(src, "string")
                        )
                    )
                    with anyio.move_on_after(2):
                        event = await sub.__anext__()
                        break
            assert str(event.uri) == "pyri://procedures/mcp_res_proc.py"

    try:
        _run_with(mcp_server, legacy, mode="legacy", message_handler=handler)
        _run_with(mcp_server, listen)
    finally:
        variable_storage.delete_variable("globals", "mcp_res_speed")
        variable_storage.delete_variable("procedure", "mcp_res_proc")


def test_mcp_debug(mcp_server, variable_storage):
    """Debugging through the MCP server: a PyRI procedure stepped, a line breakpoint, its variables and its result;
    a Blockly procedure with a breakpoint on a block named by its tree path"""
    util.add_procedure(
        variable_storage,
        "mcp_dbg_py",
        "def mcp_dbg_py(a):\n    x = 20\n    y = x + 1\n    print('y ' + str(y) + a)\n    proc_result_set('DBG')\n",
        "pyri",
    )
    util.add_procedure(
        variable_storage,
        "mcp_dbg_bly",
        {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "procedures_defnoreturn",
                        "id": "proc",
                        "fields": {"NAME": "mcp_dbg_bly"},
                        "inputs": {
                            "STACK": {
                                "block": {
                                    "type": "variables_set",
                                    "id": "set",
                                    "fields": {"VAR": {"id": "v1"}},
                                    "inputs": {"VALUE": {"block": {"type": "math_number", "fields": {"NUM": 5}}}},
                                    "next": {
                                        "block": {
                                            "type": "text_print",
                                            "id": "print",
                                            "inputs": {"TEXT": {"block": {"type": "text", "fields": {"TEXT": "bly"}}}},
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            },
            "variables": [{"name": "my var", "id": "v1"}],
        },
        "blockly",
    )

    async def call(client, name, args=None):
        return _result(await client.call_tool(name, args or {}))

    async def check(client):
        s = await call(client, "get_execution_state")
        assert s["debug_supported"], s

        s = await call(client, "debug_procedure", {"name": "mcp_dbg_py", "params": ["!"]})
        assert s["run_state"] == "paused" and s["pause_reason"] == "entry", s
        assert s["procedure_name"] == "mcp_dbg_py"
        s = await call(client, "debug_step", {"kind": "over"})
        assert s["pause_reason"] == "step" and s["frames"][-1]["line"] == 3, s
        v = await call(client, "get_frame_variables")
        assert {x["name"]: x["value"] for x in v["variables"]}["x"] == "20", v

        r = await call(client, "set_breakpoints", {"name": "mcp_dbg_py", "lines": [5]})
        assert r["lines"] == [5], r
        s = await call(client, "debug_continue")
        assert s["pause_reason"] == "breakpoint" and s["frames"][-1]["line"] == 5, s
        v = await call(client, "get_frame_variables", {"frame": -1})
        assert {x["name"]: x["value"] for x in v["variables"]}["y"] == "21", v
        s = await call(client, "debug_continue")
        assert s["run_state"] == "completed", s
        assert s["result"]["result_code"] == "DBG" and s["result"]["printed"] == ["y 21!"], s
        await call(client, "clear_breakpoints")

        assert "No block at body[5]" in _error(
            await client.call_tool("set_breakpoints", {"name": "mcp_dbg_bly", "blocks": ["body[5]"]})
        )
        await call(client, "set_breakpoints", {"name": "mcp_dbg_bly", "blocks": ["body[1]"]})
        s = await call(client, "debug_procedure", {"name": "mcp_dbg_bly"})
        assert s["frames"][-1]["block"] == "procedure", s
        s = await call(client, "debug_continue")
        assert s["pause_reason"] == "breakpoint" and s["frames"][-1]["block"] == "body[1].text_print", s
        v = await call(client, "get_frame_variables")
        assert {x["name"]: x["value"] for x in v["variables"]}["my var"] == "5", v
        await call(client, "clear_breakpoints")
        s = await call(client, "debug_continue")
        assert s["run_state"] == "completed" and s["result"]["printed"] == ["bly"], s

    try:
        _run(mcp_server, check)
    finally:
        for n in ("mcp_dbg_py", "mcp_dbg_bly"):
            try:
                variable_storage.delete_variable("procedure", n)
            except Exception:
                pass


def test_mcp_find_and_add_devices(mcp_server, sim_devices, raw_service):
    """find_devices, check_service_url, add_device (by identifier, by detected service, by URL) and remove_device,
    against the device manager"""
    robot = util.SIM_DEVICES["robot"]

    async def call(client, name, args=None):
        return _result(await client.call_tool(name, args or {}))

    async def check(client):
        found = (await call(client, "find_devices"))["found"]
        [r] = [d for d in found if d["device"].split("|")[0] == robot]
        assert r["is_device"] and "robot" in r["added_as"], r
        assert "quiet_hidden" in await call(client, "find_devices")
        assert not [d for d in found if d["device"].startswith("pyri_")]

        # A second robot nickname for the same simulator robot, then gone again
        a = await call(client, "add_device", {"nickname": "mcp_robot2", "device": r["device"]})
        assert a["added"], a
        assert "already a device named mcp_robot2" in _error(
            await client.call_tool("add_device", {"nickname": "mcp_robot2", "device": r["device"]})
        )
        found = (await call(client, "find_devices", {"query": robot}))["found"]
        assert "mcp_robot2" in found[0]["added_as"]
        assert (await call(client, "remove_device", {"nickname": "mcp_robot2"}))["removed"]

        # The raw service: found only with services, added by node and service name
        async def raw():
            services = (await call(client, "find_devices", {"services": True}))["found"]
            return [s for s in services if s["service_name"] == util.RAW_SERVICE_NAME]

        with anyio.fail_after(60):
            while not (raws := await raw()):
                await anyio.sleep(1)
        assert not raws[0]["is_device"] and raws[0]["device"] == ""
        await call(
            client,
            "add_device",
            {"nickname": "mcp_raw", "node": raws[0]["node"], "service_name": util.RAW_SERVICE_NAME},
        )
        assert "mcp_raw" in [d["nickname"] for d in await call(client, "list_devices")]
        await call(client, "remove_device", {"nickname": "mcp_raw"})

        c = await call(client, "check_service_url", {"url": util.RAW_SERVICE_URL})
        assert c["is_device"] is False and c["info"]["root_object_type"] == util.RAW_SERVICE_TYPE, c
        a = await call(client, "add_device", {"nickname": "mcp_raw_url", "url": util.RAW_SERVICE_URL})
        assert a["added"]
        await call(client, "remove_device", {"nickname": "mcp_raw_url"})
        assert _error(await client.call_tool("check_service_url", {"url": "rr+tcp://localhost:1?service=x"}))

        assert "PyRI's own services" in _error(
            await client.call_tool("remove_device", {"nickname": "variable_storage"})
        )

    try:
        _run(mcp_server, check)
    finally:
        for n in ("mcp_robot2", "mcp_raw", "mcp_raw_url"):
            try:
                sim_devices.remove_device(n)
            except Exception:
                pass


def test_mcp_plugin_tools(mcp_server, sim_devices, mini_sim):
    """pyri-robotics' subtools: list_plugin_tools lists them, and plugin_read runs robotics.get_robot_state against the
    simulator robot"""

    async def check(client):
        tools = _result(await client.call_tool("list_plugin_tools", {"plugin": "robotics"}))["tools"]
        by_name = {t["name"]: t for t in tools}
        entry = by_name["robotics.get_robot_state"]
        assert entry["kind"] == "read" and entry["runs_in"] == "client"
        assert entry["input_schema"]["properties"]["robot"]["default"] == "robot"

        q_sim = np.asarray(mini_sim.robot_state.PeekInValue()[0].joint_position)
        r = _result(await client.call_tool("plugin_read", {"tool": "robotics.get_robot_state"}))
        state = r["result"]
        assert state["robot"] == "robot"
        np.testing.assert_allclose(state["joint_position_rad"], q_sim, atol=1e-3)
        np.testing.assert_allclose(state["joint_position_deg"], np.rad2deg(q_sim), atol=0.1)
        assert len(state["joint_lower_limit_deg"]) == len(q_sim)
        assert len(state["end_pose"]["position_m"]) == 3 and len(state["end_pose"]["orientation_quaternion_wxyz"]) == 4
        assert isinstance(state["command_mode"], str) and isinstance(state["state_flags"], list)

        e = _error(
            await client.call_tool("plugin_read", {"tool": "robotics.get_robot_state", "arguments": {"robot": "nope"}})
        )
        assert "robotics.get_robot_state failed" in e and "nope" in e

    _run(mcp_server, check)


MCP_CELL = '''
from pyri.user_module import tool
from pyri.robotics.sandbox_functions import robot_get_joint_position, robot_movej
import math


@tool(kind="read")
def where() -> list:
    """The robot's joint positions in degrees"""
    print("reading")
    return [math.degrees(q) for q in robot_get_joint_position()]


@tool(kind="read")
def sneaky() -> None:
    """A read subtool that tries to move the robot"""
    robot_movej(robot_get_joint_position(), 10, True)
'''


def test_mcp_sandbox_subtools(mcp_server, sim_devices, mini_sim, variable_storage):
    """Subtools that run in the sandbox: robotics.move_joints and a user module's @tool subtools; a read subtool
    can't move the robot; a long move returns its run number, get_plugin_action follows it, and stop_all and a
    cancelled call stop it"""
    util.add_user_module(variable_storage, "mcp_cell", MCP_CELL)

    def sim_deg():
        return np.rad2deg(np.asarray(mini_sim.robot_state.PeekInValue()[0].joint_position))

    async def wait_stopped():
        """Wait until the simulator robot stops moving; returns its joint positions"""
        q = sim_deg()
        for _ in range(50):
            await anyio.sleep(0.3)
            q2 = sim_deg()
            if np.allclose(q, q2, atol=0.01):
                return q2
            q = q2
        raise AssertionError("the robot didn't stop")

    async def check(client):
        tools = {t["name"]: t for t in _result(await client.call_tool("list_plugin_tools", {}))["tools"]}
        assert tools["robotics.move_joints"]["runs_in"] == "sandbox" and tools["robotics.move_joints"]["kind"] == "run"
        assert tools["robotics.move_linear"]["input_schema"]["required"] == ["position_m", "orientation_rpy_deg"]
        assert tools["mcp_cell.where"]["user_module"] == "mcp_cell" and tools["mcp_cell.where"]["kind"] == "read"
        functions = {f["name"]: f for f in _result(await client.call_tool("list_sandbox_functions", {"full": True}))}
        assert functions["robot_movej"]["physical"] is True and "physical" not in functions["robot_get_joint_position"]

        target = [10.0, -80.0, 80.0, -90.0, -80.0, 15.0]
        r = _result(
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": target, "speed": 100}, "wait": 30},
            )
        )
        assert r["status"] == "success", r
        np.testing.assert_allclose(r["result"]["joint_position_deg"], target, atol=0.5)
        np.testing.assert_allclose(sim_deg(), target, atol=0.5)
        assert r["run_number"] > 0

        r = _result(await client.call_tool("plugin_read", {"tool": "mcp_cell.where"}))
        np.testing.assert_allclose(r["result"], target, atol=0.5)
        assert r["printed"] == ["reading"]

        e = _error(await client.call_tool("plugin_read", {"tool": "mcp_cell.sneaky"}))
        assert "mcp_cell.sneaky failed" in e and "moves hardware" in e

        e = _error(
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": [500, 0, 0, 0, 0, 0]}},
            )
        )
        assert "robotics.move_joints failed" in e

        e = _error(await client.call_tool("plugin_action", {"tool": "robotics.move_joints", "arguments": {}}))
        assert "joint_position_deg: required" in e

        # A slow move: still running after the wait; stop_all stops it
        far = [-60.0, -60.0, 60.0, -90.0, -60.0, -40.0]
        r = _result(
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": far, "speed": 5}, "wait": 0.5},
            )
        )
        assert r["status"] == "running", r
        n = r["run_number"]
        r = _result(await client.call_tool("get_plugin_action", {"run_number": n, "wait": 0.5}))
        assert r["status"] == "running"
        _result(await client.call_tool("stop_all", {}))
        e = _error(await client.call_tool("get_plugin_action", {"run_number": n, "wait": 15}))
        assert f"robotics.move_joints was stopped (run {n})" in e or "failed" in e, e
        q_stopped = await wait_stopped()
        assert not np.allclose(q_stopped, far, atol=1.0)

        # A cancelled call stops its run
        with anyio.move_on_after(1.5):
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": far, "speed": 5}, "wait": 30},
            )
        q_cancelled = await wait_stopped()
        assert not np.allclose(q_cancelled, far, atol=1.0)
        assert not np.allclose(q_cancelled, q_stopped, atol=0.05), "the cancelled move didn't start"

        # The sandbox is free again
        r = _result(
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": target, "speed": 100}, "wait": 30},
            )
        )
        assert r["status"] == "success", r

    try:
        _run(mcp_server, check)
    finally:
        try:
            variable_storage.delete_variable("user_module", "mcp_cell")
        except Exception:
            pass


def test_mcp_jog_subtools(mcp_server, sim_devices, mini_sim):
    """robotics.jog_to_joints and jog_joint jog the simulator robot through the jog service, at most at
    --max-jog-speed; a long jog returns an action id; stop_jog, stop_all and a cancelled call stop it; nothing else
    runs while it moves, and it doesn't start while the sandbox runs something"""

    def sim_deg():
        return np.rad2deg(np.asarray(mini_sim.robot_state.PeekInValue()[0].joint_position))

    async def wait_stopped():
        q = sim_deg()
        for _ in range(50):
            await anyio.sleep(0.3)
            q2 = sim_deg()
            if np.allclose(q, q2, atol=0.01):
                return q2
            q = q2
        raise AssertionError("the robot didn't stop")

    def jog(target, speed=25, wait=30):
        return {
            "tool": "robotics.jog_to_joints",
            "arguments": {"joint_position_deg": target, "speed": speed},
            "wait": wait,
        }

    async def check(client):
        tools = {
            t["name"]: t for t in _result(await client.call_tool("list_plugin_tools", {"plugin": "robotics"}))["tools"]
        }
        assert tools["robotics.jog_to_joints"]["runs_in"] == "client" and tools["robotics.stop_jog"]["kind"] == "stop"

        home = [0.0, -80.0, 80.0, -90.0, -80.0, 0.0]
        r = _result(await client.call_tool("plugin_action", jog(home)))
        assert r["status"] == "success", r
        np.testing.assert_allclose(r["result"]["joint_position_deg"], home, atol=0.5)
        np.testing.assert_allclose(sim_deg(), home, atol=0.5)

        r = _result(
            await client.call_tool(
                "plugin_action",
                {
                    "tool": "robotics.jog_joint",
                    "arguments": {"joint": 1, "position_deg": 10, "relative": True},
                    "wait": 30,
                },
            )
        )
        assert r["status"] == "success", r
        np.testing.assert_allclose(sim_deg(), [10.0] + home[1:], atol=0.5)

        e = _error(await client.call_tool("plugin_action", jog(home, speed=50)))
        assert "above the client's limit for jogging, 25%" in e
        e = _error(await client.call_tool("plugin_action", jog([500, 0, 0, 0, 0, 0])))
        assert "robotics.jog_to_joints failed" in e and "limits" in e

        # A long jog: still moving after the wait; nothing else moves meanwhile; stop_jog stops it
        far = [-70.0, -60.0, 60.0, -90.0, -60.0, -50.0]
        r = _result(await client.call_tool("plugin_action", jog(far, speed=3, wait=0.5)))
        assert r["status"] == "running", r
        aid = r["action_id"]
        assert len(r["progress"]["joint_position_deg"]) == 6
        e = _error(await client.call_tool("run_procedure", {"name": "anything"}))
        assert "is still moving" in e
        r = _result(await client.call_tool("plugin_action", {"tool": "robotics.stop_jog"}))
        q_stopped = await wait_stopped()
        assert not np.allclose(q_stopped, far, atol=1.0)
        r = _result(await client.call_tool("get_plugin_action", {"action_id": aid, "wait": 20}))
        assert r["status"] != "running", r

        # stop_all stops a jog
        r = _result(await client.call_tool("plugin_action", jog(home, speed=3, wait=0.5)))
        assert r["status"] == "running", r
        aid = r["action_id"]
        r = _result(await client.call_tool("stop_all", {}))
        assert r["actions_stopped"] == [aid]
        q_stopped2 = await wait_stopped()
        assert not np.allclose(q_stopped2, home, atol=1.0) and not np.allclose(q_stopped2, q_stopped, atol=0.05)
        r = _result(await client.call_tool("get_plugin_action", {"action_id": aid, "wait": 20}))
        assert r["status"] == "stopped", r

        # A cancelled call stops its jog
        with anyio.move_on_after(1.5):
            await client.call_tool("plugin_action", jog(far, speed=3))
        q_cancelled = await wait_stopped()
        assert not np.allclose(q_cancelled, far, atol=1.0) and not np.allclose(q_cancelled, q_stopped2, atol=0.05)

        # Not while the sandbox runs something
        r = _result(
            await client.call_tool(
                "plugin_action",
                {"tool": "robotics.move_joints", "arguments": {"joint_position_deg": far, "speed": 2}, "wait": 0.5},
            )
        )
        assert r["status"] == "running", r
        e = _error(await client.call_tool("plugin_action", jog(home)))
        assert "The sandbox is running" in e
        _result(await client.call_tool("stop_all", {}))
        await wait_stopped()

        r = _result(await client.call_tool("plugin_action", jog(home)))
        assert r["status"] == "success", r

    _run(mcp_server, check)


def test_mcp_long_jog(mcp_server, sim_devices, mini_sim):
    """A jog longer than Robot Raconteur's 15 s request timeout still ends at its target: the subtool follows the
    robot instead of waiting in one request"""

    async def check(client):
        def jog(target, speed, wait=30):
            return {
                "tool": "robotics.jog_to_joints",
                "arguments": {"joint_position_deg": target, "speed": speed},
                "wait": wait,
            }

        start = [0.0, -80.0, 80.0, -90.0, -80.0, 0.0]
        assert _result(await client.call_tool("plugin_action", jog(start, 25)))["status"] == "success"
        target = [-75.0] + start[1:]
        r = _result(await client.call_tool("plugin_action", jog(target, 2, wait=5)))
        while r["status"] == "running":
            r = _result(await client.call_tool("get_plugin_action", {"action_id": r["action_id"], "wait": 30}))
        assert r["status"] == "success", r
        np.testing.assert_allclose(r["result"]["joint_position_deg"], target, atol=0.2)

    _run(mcp_server, check)


def test_mcp_vision_subtools(mcp_server, sim_devices, variable_storage):
    """pyri-vision's subtools: view_camera and view_image return images the client sees, capture_image saves a
    capture bundle"""
    import base64

    import cv2

    def image(r):
        assert not r.is_error, r.content
        data = json.loads(r.content[0].text)
        images = [c for c in r.content if c.type == "image"]
        assert len(images) == 1 and images[0].mime_type == "image/jpeg"
        arr = cv2.imdecode(np.frombuffer(base64.b64decode(images[0].data), dtype=np.uint8), cv2.IMREAD_COLOR)
        assert arr is not None
        return data, arr

    async def check(client):
        tools = {
            t["name"]: t for t in _result(await client.call_tool("list_plugin_tools", {"plugin": "vision"}))["tools"]
        }
        assert tools["vision.view_camera"]["kind"] == "read" and tools["vision.capture_image"]["kind"] == "write"

        data, arr = image(
            await client.call_tool("plugin_read", {"tool": "vision.view_camera", "arguments": {"max_size": 320}})
        )
        assert data["result"]["image"] == {"image": 1, "mime_type": "image/jpeg"}
        w, h = data["result"]["width"], data["result"]["height"]
        assert max(arr.shape[:2]) == min(320, max(w, h))
        # The simulator rendered something
        assert arr.std() > 5

        r = _result(
            await client.call_tool(
                "plugin_action", {"tool": "vision.capture_image", "arguments": {"global_name": "mcp_cap"}}
            )
        )
        assert r["result"]["image_global"] == "mcp_cap" and r["result"]["state_global"] == "mcp_cap_state"
        assert "image" not in r["result"]
        info = variable_storage.getf_variable_info("globals", "mcp_cap")
        assert "kind:image" in info.tags and "image_capture:mcp_cap" in info.tags

        data, arr = image(
            await client.call_tool("plugin_read", {"tool": "vision.view_image", "arguments": {"name": "mcp_cap"}})
        )
        assert (data["result"]["width"], data["result"]["height"]) == (r["result"]["width"], r["result"]["height"])

        e = _error(
            await client.call_tool("plugin_read", {"tool": "vision.view_image", "arguments": {"name": "mcp_cap_state"}})
        )
        assert "not an image" in e
        e = _error(
            await client.call_tool(
                "plugin_action", {"tool": "vision.capture_image", "arguments": {"global_name": "mcp_cap"}}
            )
        )
        assert "vision.capture_image failed" in e

    try:
        _run(mcp_server, check)
    finally:
        try:
            variable_storage.delete_bundle("globals", "mcp_cap", True)
        except Exception:
            pass


def test_mcp_git(mcp_server, variable_storage, tmp_path):
    """The database snapshots in git tools, against the variable storage service's git and a bare repository"""
    import subprocess

    util.add_global(variable_storage, "mcp_git_value", "string", "one")
    remote = tmp_path / "mcp_remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)

    def value():
        return variable_storage.getf_variable_value("globals", "mcp_git_value").data

    async def check(client):
        assert _result(await client.call_tool("git_status", {}))["git_found"]
        s = _result(
            await client.call_tool(
                "set_git_settings",
                {"remote_url": remote.as_uri(), "branch": "main", "author_name": "PyRI MCP", "lfs": False,
                 "include_timestamps": False},
            )
        )  # fmt: skip
        assert s["remote_url"] == remote.as_uri()
        first = _result(await client.call_tool("git_snapshot", {"message": "MCP snapshot 1"}))
        assert first["pushed"]
        variable_storage.setf_variable_value("globals", "mcp_git_value", RR.VarValue("two", "string"))
        _result(await client.call_tool("git_snapshot", {"message": "MCP snapshot 2"}))
        history = _result(await client.call_tool("git_history", {"count": 2}))
        assert [c["message"] for c in history] == ["MCP snapshot 2", "MCP snapshot 1"]
        assert history[0]["author"] == "PyRI MCP"

        args = {"commit": first["commit"], "select": ["globals/mcp_git_value"], "overwrite": True}
        plan = _result(await client.call_tool("git_import", args))
        assert plan["dry_run"] and [e["action"] for e in plan["entries"]] == ["changed"]
        assert value() == "two"
        r = _result(await client.call_tool("git_import", {**args, "dry_run": False}))
        assert r["applied"]
        assert value() == "one"

    try:
        _run(mcp_server, check)
    finally:
        variable_storage.delete_variable("globals", "mcp_git_value")
