"""Fixtures that run the mini training simulator and the PyRI services for the integration tests.

The simulator runs headless (robotraconteur-mini-training-sim --headless) and pyri-core starts all PyRI services, as
a user would run them. The services use a new database in a temporary directory, and HOME points to a temporary
directory, so the tests do not use or change the user's PyRI data.

Logs: the simulator, pyri-core and service logs are written to the PYRI_TEST_LOG_DIR directory if set, otherwise to
the pytest temporary directory. The fixture prints their location at the end of the session.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from RobotRaconteur.Client import RRN

import pyri_test_util as util


def _start(args, log_path, env):
    log = open(log_path, "w")
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=env, **kwargs)
    p.log_file = log
    return p


def _stop(p, timeout):
    if p.poll() is None:
        if sys.platform == "win32":
            p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    p.log_file.close()


@pytest.fixture(scope="session")
def pyri_logs(tmp_path_factory):
    log_dir = os.environ.get("PYRI_TEST_LOG_DIR")
    if log_dir:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
    else:
        log_dir = tmp_path_factory.mktemp("logs")
    yield log_dir
    print(f"\nPyRI integration test logs: {log_dir}")


@pytest.fixture(scope="session")
def pyri_env(tmp_path_factory, pyri_logs):
    """The environment for the simulator and PyRI processes: a temporary HOME, with logs going to pyri_logs"""
    home = tmp_path_factory.mktemp("home")
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    # platformdirs puts pyri-core's service logs under the state directory on Linux and LOCALAPPDATA on Windows
    env["XDG_STATE_HOME"] = str(pyri_logs / "state")
    env["LOCALAPPDATA"] = str(pyri_logs / "localappdata")
    env["PYTHONUNBUFFERED"] = "1"
    return env


@pytest.fixture(scope="session")
def mini_sim(pyri_env, pyri_logs):
    """The mini training simulator, headless. Yields a client connection to the sim robot."""
    p = _start(
        [util.console_script("robotraconteur-mini-training-sim"), "--headless"], pyri_logs / "mini_sim.txt", pyri_env
    )
    try:
        robot = util.wait_connect(util.SIM_ROBOT_URL, timeout=60, process=p, log_path=pyri_logs / "mini_sim.txt")
        yield robot
    finally:
        _stop(p, 15)


@pytest.fixture(scope="session")
def pyri_core(mini_sim, pyri_env, pyri_logs, tmp_path_factory):
    """pyri-core with all the PyRI services and the default devices. Yields a client connection to the device
    manager."""
    db_file = tmp_path_factory.mktemp("db") / "pyri.db"
    p = _start([util.console_script("pyri-core"), f"--db-file={db_file}"], pyri_logs / "pyri_core.txt", pyri_env)
    try:
        device_manager = util.wait_connect(
            util.DEVICE_MANAGER_URL, timeout=60, process=p, log_path=pyri_logs / "pyri_core.txt"
        )

        def default_devices_active():
            assert p.poll() is None, "pyri-core exited"
            active = {d.nickname for d in device_manager.getf_active_devices()}
            return util.DEFAULT_DEVICES <= active

        util.wait_for(default_devices_active, timeout=90, message="the default devices were not added")
        yield device_manager
    finally:
        _stop(p, 30)


@pytest.fixture(scope="session")
def sim_devices(pyri_core):
    """Adds the simulator's robot, gripper and camera to the device manager as robot, tool and camera, and waits
    until the devices states service reports them ready. Yields the device manager."""
    device_manager = pyri_core

    def detected():
        names = {str(d.device.name): d.device for d in device_manager.getf_detected_devices()}
        return names if set(util.SIM_DEVICES.values()) <= set(names) else None

    detected_devices = util.wait_for(detected, timeout=60, message="the simulator devices were not detected")
    active = {d.nickname for d in device_manager.getf_active_devices()}
    for nickname, device_name in util.SIM_DEVICES.items():
        if nickname not in active:
            device_manager.add_device(detected_devices[device_name], nickname, [])

    devices_states = util.connect(util.DEVICES_STATES_URL)

    def ready():
        states = devices_states.devices_states.PeekInValue()[0].devices_states
        return all(n in states and states[n].connected and states[n].ready for n in util.SIM_DEVICES)

    util.wait_for(ready, timeout=60, message="the simulator devices are not ready")
    yield device_manager


@pytest.fixture(scope="session")
def raw_service(pyri_env, pyri_logs):
    """A raw Robot Raconteur service (not a device), at util.RAW_SERVICE_URL. Yields a client connection to it."""
    log_path = pyri_logs / "raw_service.txt"
    p = _start(
        [sys.executable, str(Path(__file__).parent / "raw_service.py"), util.RAW_SERVICE_NODE, "52599"],
        log_path,
        pyri_env,
    )
    try:
        yield util.wait_connect(util.RAW_SERVICE_URL, timeout=30, process=p, log_path=log_path)
    finally:
        _stop(p, 15)


@pytest.fixture(scope="session")
def variable_storage(pyri_core):
    return util.connect(util.VARIABLE_STORAGE_URL)


@pytest.fixture(scope="session")
def sandbox(pyri_core):
    return util.connect(util.SANDBOX_URL)


@pytest.fixture(scope="session")
def program_master(pyri_core):
    return util.connect(util.PROGRAM_MASTER_URL)


@pytest.fixture(scope="session")
def camera_viewer_service(pyri_core):
    return util.connect(util.CAMERA_VIEWER_URL)


@pytest.fixture(scope="session", autouse=True)
def _rr_node():
    yield
    RRN.Shutdown()
