# PyRI Integration Tests

Integration and end-to-end tests for the PyRI Robotics Programming Environment. The unit tests for each package live in that
package's folder. This repository tests the packages working together:

- **Service tests:** start `pyri-core` and the
  [Robot Raconteur mini training simulator](https://github.com/robotraconteur/robotraconteur-mini-training-sim) (UR5e
  robot, vacuum gripper and overhead camera, run with `--headless`), then drive the PyRI services as a Robot Raconteur
  client.
- **Browser tests:** drive the WebUI with [Playwright](https://playwright.dev/python/).

The tests run in podman, so the services and Robot Raconteur discovery stay off the local network.

## Running the tests

The tests need the PyRI repositories (`pyri-core`, `pyri-robotics` and `pyri-vision`, from `pyri.repos` in
pyri-core) next to this repository, as in a development workspace. To run them in podman:

```sh
podman/run_tests.sh            # pytest arguments may follow, for example -k sandbox
```

The script builds the test image (`podman/Containerfile`: Python, Xvfb, Qt's system libraries, the simulator from
PyPI and the third-party dependencies) if it does not exist or the Containerfile has changed, installs the
repositories from read-only copies, and runs pytest with no network. `PYTHON_VERSION` selects the Python version
(default 3.14). The logs of the simulator, `pyri-core` and each service, and `junit.xml`, are written to a new
directory under `/tmp` (or `PYRI_TEST_OUT`); the script prints its location.

The tests can also run without podman in an environment with the packages installed (`pip install -e` of each
package, then `pytest`). They use the services' fixed ports (59901-59906, 55906-55921) and the simulator's
(52511, 52521, 59823), so nothing else may be using them.

## Service tests

`tests/conftest.py` starts the simulator and `pyri-core` once for the session, with a new database and a temporary
`HOME`. `tests/test_services.py` checks:

- the default devices (the PyRI services) are added and the simulator's robot, gripper and camera are detected and
  added as `robot`, `tool` and `camera`
- the variable storage
- procedures in the sandbox, as PyRI (Python) source and as Blockly, including the restriction on imports
- `robot_movej` from PyRI and Blockly procedures moves the simulated robot
- the program master runs a two step program
- the camera viewer service returns a rendered image from the simulated camera

## Status

The service tests run. The browser tests will follow the WebUI's move to current Pyodide.
