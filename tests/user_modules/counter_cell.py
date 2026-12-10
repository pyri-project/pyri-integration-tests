"""A user module for the raw counter service (tests/raw_service.py, experimental.pyri_test_raw.RawCounter).

Add the counter as a device with the nickname "counter": Devices → Add Device → Services → raw_counter, or Add by
URL with rr+tcp://localhost:52599?service=raw_counter. Then store this file as the user module "counter_cell" (in VS
Code, or with pyri-cli). Procedures can then call counter_get() and counter_increment(), Blockly has them in the
"Counter" category, and the procedure counter_cell.count_up can run from the procedure list.
"""

from pyri.sandbox_context import PyriSandboxContext
from pyri.sandbox_functions.sandbox_functions import proc_result_set
from pyri.user_module import blockly_category, procedure, sandbox_function

blockly_category("Counter", 30)


def _counter(nickname):
    # The client of the device, connected by the device manager (as the robotics functions get their services)
    return PyriSandboxContext.device_manager.get_device_client(nickname, 1)


@sandbox_function(
    category="Counter",
    fields=("NICKNAME",),
    blockly={
        "type": "counter_get",
        "message0": "count of %1",
        "args0": [{"type": "field_input", "name": "NICKNAME", "text": "counter"}],
        "output": "Number",
        "colour": 30,
        "tooltip": "The count of a raw counter service",
    },
)
def counter_get(nickname: str = "counter"):
    """The count of the counter device"""
    return int(_counter(nickname).count)


@sandbox_function(
    category="Counter",
    fields=("NICKNAME",),
    blockly={
        "type": "counter_increment",
        "message0": "increment %1",
        "args0": [{"type": "field_input", "name": "NICKNAME", "text": "counter"}],
        "output": "Number",
        "colour": 30,
        "tooltip": "Add one to the counter, and return the new count",
    },
)
def counter_increment(nickname: str = "counter"):
    """Add one to the counter device's count, and return the new count"""
    return int(_counter(nickname).increment())


@procedure
def count_up(times: int = 3, nickname: str = "counter"):
    """Increment the counter a number of times, printing each count. The result is DONE, or EMPTY when times is not
    positive. The default values let it run from the procedure list or as a program step."""
    if times <= 0:
        proc_result_set("EMPTY")
        return
    print(f"{nickname} starts at {counter_get(nickname)}")
    for _ in range(times):
        print(f"{nickname} is now {counter_increment(nickname)}")
    proc_result_set("DONE")
