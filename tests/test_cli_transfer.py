"""pyri-cli procedure export and import of procedures and user modules, against the running services"""

import json
import subprocess

import pyri_test_util as util

MODULE = """
from pyri.user_module import procedure, sandbox_function


@sandbox_function
def xfer_double(x):
    return x * 2


@procedure
def hello():
    print("hello from xfer_mod")
"""

PROC = """
def xfer_main():
    print(xfer_double(21))
    xfer_mod.hello()
"""

BLOCKLY = {
    "blocks": {
        "languageVersion": 0,
        "blocks": [
            {
                "type": "procedures_defnoreturn",
                "id": "p",
                "x": 0,
                "y": 0,
                "fields": {"NAME": "xfer_blockly"},
                "inputs": {
                    "STACK": {
                        "block": {
                            "type": "text_print",
                            "id": "t",
                            "inputs": {"TEXT": {"block": {"type": "text", "id": "s", "fields": {"TEXT": "blockly"}}}},
                        }
                    }
                },
            }
        ],
    }
}

NAMES = ["xfer_main", "xfer_blockly", "xfer_mod"]


def cli(*args):
    p = subprocess.run(
        [util.console_script("pyri-cli"), *args, "--device-manager-url", util.DEVICE_MANAGER_URL],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return p.returncode, p.stdout + p.stderr


def names_args():
    return [a for n in NAMES for a in ("--name", n)]


def define_tag_category(variable_storage, category):
    if category in {c.category for c in variable_storage.getf_tag_categories()}:
        return
    c = util.RRN.NewStructure("tech.pyri.variable_storage.TagCategory", variable_storage)
    c.category = category
    c.doc = "integration test"
    c.color = "#4e79a7"
    c.cardinality = "many"
    c.open_names = True
    c.bundle_attribute = False
    c.param_type = "none"
    c.source = ""
    c.extended = {}
    variable_storage.add_tag_category(c)


def test_export_import_round_trip(variable_storage, sandbox, tmp_path):
    define_tag_category(variable_storage, "xfertest")
    util.add_user_module(variable_storage, "xfer_mod", MODULE)
    util.add_procedure(variable_storage, "xfer_main", PROC, "pyri")
    util.add_procedure(variable_storage, "xfer_blockly", BLOCKLY, "blockly")
    variable_storage.update_variable_tags("procedure", "xfer_main", [], ["xfertest:cell"])

    out = tmp_path / "export"
    code, text = cli("procedure", "export", str(out), *names_args())
    assert code == 0, text
    assert (out / "procedures" / "xfer_main.py").read_text() == PROC
    assert json.loads((out / "procedures" / "xfer_blockly.blockly.json").read_text()) == BLOCKLY
    assert (out / "user_modules" / "xfer_mod.py").read_text() == MODULE

    # Existing items are skipped
    code, text = cli("proc", "import", str(out), *names_args())
    assert code == 0 and "skipped 3" in text, text

    for device, name in [("procedure", "xfer_main"), ("procedure", "xfer_blockly"), ("user_module", "xfer_mod")]:
        variable_storage.delete_variable(device, name)

    code, text = cli("proc", "import", str(out), "--dry-run", *names_args())
    assert code == 0 and "Would import 3" in text, text
    assert "xfer_main" not in variable_storage.getf_variable_names("procedure")

    code, text = cli("proc", "import", str(out), *names_args())
    assert code == 0 and "Imported 3" in text, text
    assert "xfertest:cell" in variable_storage.getf_variable_tags("procedure", "xfer_main")

    res = util.run_procedure(sandbox, "xfer_main")
    assert list(res.printed) == ["42", "hello from xfer_mod"]
    res = util.run_procedure(sandbox, "xfer_blockly")
    assert list(res.printed) == ["blockly"]

    # Overwrite replaces the module, and the next run uses it
    (out / "user_modules" / "xfer_mod.py").write_text(MODULE.replace("x * 2", "x * 3"))
    code, text = cli("proc", "import", str(out), "--user-modules", "--overwrite")
    assert code == 0 and "Replaced user module xfer_mod" in text, text
    res = util.run_procedure(sandbox, "xfer_main")
    assert list(res.printed)[0] == "63"

    # A bad file fails, and the exit code says so
    (out / "procedures" / "xfer_main.py").write_text("def other():\n    pass\n")
    code, text = cli("proc", "import", str(out), "--name", "xfer_main", "--overwrite")
    assert code == 1 and "must define a function named xfer_main" in text, text

    for device, name in [("procedure", "xfer_main"), ("procedure", "xfer_blockly"), ("user_module", "xfer_mod")]:
        variable_storage.delete_variable(device, name)
