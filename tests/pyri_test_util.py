"""Helpers for the PyRI integration tests: service URLs, waiting, and storing procedures and programs"""

import json
import shutil
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import RobotRaconteur as RR
from RobotRaconteur.Client import RRN
from pyri.util.variable_storage import new_variable_definition

SIM_ROBOT_URL = "rr+tcp://localhost:52511?service=robot"
SIM_GRIPPER_URL = "rr+tcp://localhost:52521?service=gripper"

VARIABLE_STORAGE_URL = "rr+tcp://localhost:59901?service=variable_storage"
DEVICE_MANAGER_URL = "rr+tcp://localhost:59902?service=device_manager"
SANDBOX_URL = "rr+tcp://localhost:59903?service=sandbox"
DEVICES_STATES_URL = "rr+tcp://localhost:59905?service=devices_states"
PROGRAM_MASTER_URL = "rr+tcp://localhost:59906?service=program_master"
CAMERA_VIEWER_URL = "rr+tcp://localhost:55916?service=camera_viewer"
# The raw (not a device) Robot Raconteur service of the tests (raw_service.py)
RAW_SERVICE_NODE = "pyri_test_raw"
RAW_SERVICE_NAME = "raw_counter"
RAW_SERVICE_TYPE = "experimental.pyri_test_raw.RawCounter"
RAW_SERVICE_URL = "rr+tcp://localhost:52599?service=raw_counter"

# The devices pyri-core adds by default: the PyRI services
DEFAULT_DEVICES = {
    "variable_storage",
    "devices_states",
    "sandbox",
    "program_master",
    "robotics_jog",
    "robotics_motion",
    "vision_camera_viewer",
    "vision_camera_calibration",
    "vision_robot_calibration",
    "vision_template_matching",
    "vision_aruco_detection",
}

# Nickname -> simulator device name. robot and tool are the names the robotics sandbox functions use by
# default.
SIM_DEVICES = {"robot": "ur5e_robot", "tool": "ur5e_gripper", "camera": "ur5e_cell_camera"}


def wait_for(fn, timeout, message, interval=0.5):
    """Call fn until it returns a true value, and return that value. Exceptions from fn count as false."""
    t_end = time.monotonic() + timeout
    last_exc = None
    while True:
        try:
            res = fn()
            if res:
                return res
        except AssertionError:
            raise
        except Exception as e:
            last_exc = e
        if time.monotonic() > t_end:
            raise TimeoutError(f"Timed out: {message}" + (f" (last error: {last_exc})" if last_exc else ""))
        time.sleep(interval)


def console_script(name):
    """The path of an installed console script, preferring the one next to this Python. Here rather than in
    conftest.py: tests/browser has its own conftest.py, so "from conftest import" can find the wrong one"""
    exe = shutil.which(name, path=str(Path(sys.executable).parent)) or shutil.which(name)
    assert exe is not None, f"{name} is not installed"
    return exe


def connect(url):
    return RRN.ConnectService(url)


def wait_connect(url, timeout, process=None, log_path=None):
    """Connect to a service, retrying until it is up. Fails early if process exits."""

    def try_connect():
        if process is not None and process.poll() is not None:
            log = log_path.read_text(errors="replace")[-4000:] if log_path is not None else ""
            raise AssertionError(f"Process exited with code {process.returncode} before {url} was up:\n{log}")
        return connect(url)

    return wait_for(try_connect, timeout, f"could not connect to {url}", interval=1)


def _var_consts(var_storage):
    c = RRN.GetConstants("tech.pyri.variable_storage", var_storage)
    return c["VariablePersistence"], c["VariableProtectionLevel"]


def add_procedure(var_storage, name, src, kind):
    """Store a procedure, as the WebUI does. kind is "pyri" (Python source) or "blockly" (Blockly JSON)."""
    persistence, protection = _var_consts(var_storage)
    if not isinstance(src, str):
        src = json.dumps(src)
    var_storage.add_variable3(
        new_variable_definition(
            RRN,
            var_storage,
            "procedure",
            name,
            "string",
            RR.VarValue(src, "string"),
            [f"procedure:{kind}"],
            persistence=persistence["const"],
            doc="integration test",
        ),
        True,
    )


def add_user_module(var_storage, name, src):
    """Store a user module (a Python file of sandbox functions and procedures)"""
    persistence, protection = _var_consts(var_storage)
    var_storage.add_variable3(
        new_variable_definition(
            RRN,
            var_storage,
            "user_module",
            name,
            "string",
            RR.VarValue(src, "string"),
            ["user_module:python"],
            persistence=persistence["const"],
            doc="integration test",
        ),
        True,
    )


def add_global(var_storage, name, datatype, value, tags=()):
    persistence, protection = _var_consts(var_storage)
    var_storage.add_variable3(
        new_variable_definition(
            RRN,
            var_storage,
            "globals",
            name,
            datatype,
            RR.VarValue(value, datatype),
            list(tags),
            persistence=persistence["normal"],
            doc="integration test",
        ),
        True,
    )


def compressed_image(var_storage, arr, ext=".png"):
    """A com.robotraconteur.image.CompressedImage of a BGR array, encoded as ext (".png" or ".jpg")"""
    import cv2

    ok, enc = cv2.imencode(ext, arr)
    assert ok
    img = RRN.NewStructure("com.robotraconteur.image.CompressedImage", var_storage)
    info = RRN.NewStructure("com.robotraconteur.image.ImageInfo", var_storage)
    info.width, info.height, info.step = arr.shape[1], arr.shape[0], 0
    # com.robotraconteur.image.ImageEncoding.compressed
    info.encoding = 0x6000
    img.image_info = info
    img.data = enc
    return img


def decode_image(img):
    """The BGR array of a CompressedImage"""
    import cv2

    return cv2.imdecode(np.asarray(img.data, dtype=np.uint8), cv2.IMREAD_COLOR)


def run_procedure(sandbox, name, params=None, timeout=120):
    """Run a procedure in the sandbox and return its ProcedureExecutionStatus"""
    gen = sandbox.execute_procedure(name, params or [])
    t_end = time.monotonic() + timeout
    res = None
    try:
        while True:
            assert time.monotonic() < t_end, f"Procedure {name} did not complete in {timeout} s"
            res = gen.Next()
    except RR.StopIterationException:
        pass
    return res


def make_program(program_master, steps):
    """A tech.pyri.program_master.PyriProgram. steps: list of (step_name, procedure_name); each step goes to the next
    one and the last one stops."""
    step_type = "tech.pyri.program_master.PyriProgramStep"
    next_type = "tech.pyri.program_master.PyriProgramStepNext"
    ids = [uuid.uuid4() for _ in steps]
    program = RRN.NewStructure("tech.pyri.program_master.PyriProgram", program_master)
    program.name = "main"
    program.steps = []
    program.extended = {}
    for i, (step_name, procedure_name) in enumerate(steps):
        s = RRN.NewStructure(step_type, program_master)
        s.step_name = step_name
        s.step_id = _rr_uuid(program_master, ids[i])
        s.procedure_name = procedure_name
        s.procedure_args = []
        s.extended = {}
        n = RRN.NewStructure(next_type, program_master)
        n.result = "DEFAULT"
        n.extended = {}
        if i + 1 < len(steps):
            n.op_code = 3  # jump
            n.jump_target = _rr_uuid(program_master, ids[i + 1])
        else:
            n.op_code = 1  # stop
            n.jump_target = _rr_uuid(program_master, uuid.UUID(int=0))
        s.next = [n]
        program.steps.append(s)
    return program


def _rr_uuid(client, u):
    from RobotRaconteurCompanion.Util.UuidUtil import UuidUtil

    return UuidUtil(client_obj=client).UuidFromPyUuid(u)
