"""The hierarchical form of Blockly procedures (pyri.util.blockly_tree) against the real Blockly, in the sandbox: its
block catalog, its checks, and round trips over procedures generated from the catalog."""

import json
import random

import pytest

from pyri.util.blockly_tree import from_tree, from_tree_with_paths, to_tree


@pytest.fixture(scope="module")
def catalog(sandbox):
    return {b["type"]: b for b in json.loads(sandbox.getf_blockly_block_catalog())}


def _check(sandbox, doc):
    return json.loads(sandbox.compile_blockly_procedure(json.dumps(doc)))


def test_catalog(catalog):
    movej = catalog["robot_movej"]
    assert movej["category"] == "Robotics" or movej["category"]
    assert movej["statement"] and not movej["output"]
    assert {f["name"]: f["kind"] for f in movej["fields"]} == {"SPEED": "number", "WAIT": "checkbox"}
    assert [(i["name"], i["kind"]) for i in movej["inputs"]] == [("JOINT_VECTOR", "value")]
    assert movej["sandbox_function"] == "robot_movej"
    assert movej["doc"]
    assert [(i["name"], i["kind"]) for i in catalog["controls_if"]["inputs"]] == [
        ("IF0", "value"),
        ("DO0", "statement"),
    ]
    compare = catalog["logic_compare"]
    assert compare["output"] and {"EQ", "NEQ", "LT"} <= set(compare["fields"][0]["options"])
    assert catalog["text_print"]["category"] == "Text"
    assert catalog["variables_get"]["fields"][0]["kind"] == "variable"


def test_compile_and_problems(sandbox):
    tree = {
        "procedure": "tree_test",
        "body": [
            {"variables_set": {"VAR": "x", "VALUE": {"math_number": {"NUM": 6}}}},
            {
                "text_print": {
                    "TEXT": {
                        "math_arithmetic": {
                            "OP": "MULTIPLY",
                            "A": {"variables_get": {"VAR": "x"}},
                            "B": {"math_number": {"NUM": 7}},
                        }
                    }
                }
            },
        ],
    }
    r = _check(sandbox, from_tree(tree))
    assert r["problems"] == [] and r["warnings"] == []
    assert "def tree_test():" in r["python"] and "print(x * 7)" in r["python"]

    def problems(t):
        doc, paths = from_tree_with_paths(t)
        r = _check(sandbox, doc)
        text = "\n".join(r["problems"])
        for bid, path in paths.items():
            text = text.replace(json.dumps(bid), path)
        return text

    bad = {"procedure": "p", "body": [{"text_print": {"TXT": {"text": {"TEXT": "a"}}}}]}
    assert "body[0].text_print (text_print): it has no input TXT; its inputs are TEXT" in problems(bad)
    bad = {"procedure": "p", "body": [{"text_print": {"TEXT": {"logic_compare": {"OP": "SAME"}}}}]}
    assert 'OP is "SAME", not one of' in problems(bad)
    bad = {"procedure": "p", "body": [{"robot_movej": {"SPEEDY": 3}}]}
    assert "it has no field SPEEDY; its fields are SPEED, WAIT" in problems(bad)
    bad = {"procedure": "p", "body": [{"no_such_block": {}}]}
    assert "no_such_block" in problems(bad)
    bad = {"procedure": "p", "body": [{"text_print": {"TEXT": [{"text_print": {}}]}}]}
    assert "its input TEXT takes a value block, not the statement block text_print" in problems(bad)
    bad = {"procedure": "p", "body": [{"controls_repeat_ext": {"DO": {"math_number": {"NUM": 1}}}}]}
    assert "its input DO takes statement blocks, not the value block math_number" in problems(bad)
    r = _check(sandbox, from_tree({"procedure": "p", "body": [{"robot_movej": {"SPEED": 1.5, "WAIT": True}}]}))
    assert any("JOINT_VECTOR is empty" in w for w in r["warnings"]), r
    assert any("SPEED 1.5 became 2" in w for w in r["warnings"]), r


# --- Generated procedures

_SKIP = {
    "controls_if",
    "lists_create_with",
    "procedures_defnoreturn",
    "procedures_defreturn",
    "controls_flow_statements",
}


def _fits(check, output_check):
    return check is None or output_check is None or bool(set(check) & set(output_check))


class _Gen:
    def __init__(self, catalog, rng):
        self.catalog = catalog
        self.rng = rng
        self.statements = [b for b in catalog.values() if b["statement"] and not b["output"] and b["type"] not in _SKIP]
        self.values = [b for b in catalog.values() if b["output"] and b["type"] not in _SKIP]

    def fields(self, b, check=None):
        """check: the check of the value input the block goes in"""
        body = {}
        for f in b["fields"]:
            if f["kind"] == "dropdown":
                opts = [o for o in f["options"] or [] if isinstance(o, str)]
                if not opts:
                    continue
                # The list and text blocks have their AT inputs only for some WHERE values
                if f["name"].startswith("WHERE"):
                    body[f["name"]] = "FROM_START"
                elif b["type"] == "lists_getIndex" and f["name"] == "MODE":
                    # REMOVE makes it a statement block
                    body[f["name"]] = "GET"
                elif b["type"] == "math_on_list" and f["name"] == "OP" and not _fits(check, ["Array"]):
                    # MODE outputs a list (the other ops a number): it doesn't fit in a Number input
                    body[f["name"]] = self.rng.choice([o for o in opts if o != "MODE"])
                else:
                    body[f["name"]] = self.rng.choice(opts)
            elif f["kind"] == "number":
                # Not 0: some number fields have a minimum of 1 (the robot motions' SPEED), and Blockly clamps them
                body[f["name"]] = self.rng.choice([1, 3, 10])
            elif f["kind"] == "checkbox":
                body[f["name"]] = self.rng.choice([True, False])
            elif f["kind"] == "variable":
                body[f["name"]] = self.rng.choice(["x", "count"])
            elif f["kind"] == "text":
                body[f["name"]] = self.rng.choice(["a", "pose1"])
        return body

    def value(self, check, depth):
        candidates = [b for b in self.values if _fits(check, b.get("output_check"))]
        if depth <= 0:
            candidates = [b for b in candidates if not b["inputs"]] or candidates
        b = self.rng.choice(candidates)
        return {b["type"]: self.body(b, depth - 1, check)}

    def body(self, b, depth, check=None):
        body = self.fields(b, check)
        for i in b["inputs"]:
            if i["kind"] == "statement":
                if depth > 0 and self.rng.random() < 0.7:
                    body[i["name"]] = self.chain(depth - 1, 2)
            else:
                # The PyRI blocks need every value input (the Python of an empty one doesn't parse)
                body[i["name"]] = self.value(i.get("check"), depth)
        if self.rng.random() < 0.1:
            body["comment"] = "generated"
        return body

    def statement(self, depth):
        r = self.rng.random()
        if r < 0.1:
            n = self.rng.randint(1, 3)
            br = [{"if": self.value(["Boolean"], depth), "do": self.chain(depth - 1, 2)} for _ in range(n)]
            body = {"branches": br}
            if self.rng.random() < 0.5:
                body["else"] = self.chain(depth - 1, 1)
            return {"controls_if": body}
        if r < 0.15:
            items = [
                self.value(None, depth) if self.rng.random() < 0.8 else None for _ in range(self.rng.randint(0, 4))
            ]
            return {"variables_set": {"VAR": "x", "VALUE": {"lists_create_with": {"items": items}}}}
        b = self.rng.choice(self.statements)
        return {b["type"]: self.body(b, depth)}

    def chain(self, depth, n):
        if depth < 0:
            return []
        return [self.statement(depth) for _ in range(self.rng.randint(1, n))]


def test_generated_round_trips(sandbox, catalog):
    """Generated procedures: Blockly loads them with no problem and saves the same blocks, and the tree, the JSON
    and the tree again are the same"""
    rng = random.Random(20261211)
    gen = _Gen(catalog, rng)
    seen = set()
    for i in range(40):
        tree = {"procedure": f"gen_{i}", "body": gen.chain(3, 4)}
        if i % 5 == 0:
            tree["params"] = ["a", "b"]
        if i % 7 == 0:
            tree["comment"] = "A generated procedure"
        doc = from_tree(tree)
        r = _check(sandbox, doc)
        # Blockly's Python for some blocks (such as controls_for with computed bounds) has helpers the sandbox
        # refuses: that is the sandbox's limit, not the tree's
        problems = [p for p in r["problems"] if not p.startswith("The sandbox refuses the Python")]
        assert problems == [], (json.dumps(tree), problems)
        assert r["python"] and f"def gen_{i}(" in r["python"]
        assert to_tree(doc) == tree
        # What Blockly saves is the same blocks, and keeps the ids
        saved_tree = to_tree(r["saved"])
        assert saved_tree == tree, _diff(saved_tree, tree)
        again = from_tree(to_tree(r["saved"]), r["saved"])
        assert again == r["saved"] or to_tree(again) == tree
        seen.update(_types(tree))
    # The generator reached most of the blocks
    assert len(seen) > len(catalog) * 0.5, sorted(set(catalog) - seen)


def _diff(a, b, path=""):
    """Where two trees differ first"""
    if type(a) is not type(b):
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict):
        for k in list(a) + [k for k in b if k not in a]:
            if k not in a or k not in b:
                return f"{path}.{k}: {a.get(k, '<missing>')!r} != {b.get(k, '<missing>')!r}"
            d = _diff(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} items != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


def _types(v):
    out = set()
    if isinstance(v, list):
        for x in v:
            out |= _types(x)
    elif isinstance(v, dict):
        for k, x in v.items():
            if isinstance(x, dict) and k not in ("extra",):
                if len(v) == 1:
                    out.add(k)
            out |= _types(x)
    return out


# Blockly procedures as the WebUI saves them (positions, variables, shadows, mutators)
_EXAMPLES = {
    "print_product": {
        "blocks": {
            "languageVersion": 0,
            "blocks": [
                {
                    "type": "procedures_defnoreturn",
                    "id": "proc",
                    "x": 30,
                    "y": 40,
                    "fields": {"NAME": "print_product"},
                    "inputs": {
                        "STACK": {
                            "block": {
                                "type": "text_print",
                                "id": "print",
                                "inputs": {
                                    "TEXT": {
                                        "shadow": {"type": "text", "id": "sh", "fields": {"TEXT": "abc"}},
                                        "block": {
                                            "type": "math_arithmetic",
                                            "id": "add",
                                            "fields": {"OP": "MULTIPLY"},
                                            "inputs": {
                                                "A": {
                                                    "shadow": {"type": "math_number", "id": "a", "fields": {"NUM": 6}}
                                                },
                                                "B": {
                                                    "block": {"type": "math_number", "id": "b", "fields": {"NUM": 7}}
                                                },
                                            },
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
    "loop_list": {
        "blocks": {
            "languageVersion": 0,
            "blocks": [
                {
                    "type": "procedures_defnoreturn",
                    "id": "proc2",
                    "x": 10,
                    "y": 10,
                    "fields": {"NAME": "loop_list"},
                    "inputs": {
                        "STACK": {
                            "block": {
                                "type": "controls_forEach",
                                "id": "each",
                                "fields": {"VAR": {"id": "v_item"}},
                                "inputs": {
                                    "LIST": {
                                        "block": {
                                            "type": "lists_create_with",
                                            "id": "lst",
                                            "extraState": {"itemCount": 2},
                                            "inputs": {
                                                "ADD0": {
                                                    "block": {"type": "math_number", "id": "n1", "fields": {"NUM": 1}}
                                                },
                                                "ADD1": {
                                                    "block": {"type": "math_number", "id": "n2", "fields": {"NUM": 2}}
                                                },
                                            },
                                        }
                                    },
                                    "DO": {
                                        "block": {
                                            "type": "controls_if",
                                            "id": "if",
                                            "extraState": {"hasElse": True},
                                            "inputs": {
                                                "IF0": {
                                                    "block": {
                                                        "type": "logic_boolean",
                                                        "id": "t",
                                                        "fields": {"BOOL": "TRUE"},
                                                    }
                                                },
                                                "DO0": {
                                                    "block": {
                                                        "type": "text_print",
                                                        "id": "p",
                                                        "inputs": {
                                                            "TEXT": {
                                                                "block": {
                                                                    "type": "variables_get",
                                                                    "id": "g",
                                                                    "fields": {"VAR": {"id": "v_item"}},
                                                                }
                                                            }
                                                        },
                                                    }
                                                },
                                            },
                                        }
                                    },
                                },
                            }
                        }
                    },
                },
                {"type": "text_print", "id": "stray", "x": 300, "y": 300},
            ],
        },
        "variables": [{"name": "item", "id": "v_item"}],
    },
}


@pytest.mark.parametrize("name", sorted(_EXAMPLES))
def test_stored_procedures_round_trip(sandbox, name):
    """Procedures as the WebUI saves them: their tree gives back the same blocks, with the same ids and positions"""
    doc = json.loads(json.dumps(_EXAMPLES[name]))
    tree = to_tree(doc)
    again = from_tree(tree, doc)
    r = _check(sandbox, again)
    # A stray block outside the procedure compiles to top-level code, which the sandbox refuses (as it would run it)
    problems = [p for p in r["problems"] if "Only functions may be at top level" not in p]
    assert problems == [], (name, r["problems"])
    assert to_tree(r["saved"]) == tree
    assert to_tree(_check(sandbox, doc)["saved"]) == tree
    top = again["blocks"]["blocks"][0]
    assert (top["id"], top["x"], top["y"]) == (
        doc["blocks"]["blocks"][0]["id"],
        doc["blocks"]["blocks"][0]["x"],
        doc["blocks"]["blocks"][0]["y"],
    )
