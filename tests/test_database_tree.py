"""Database trees (the variable database as files for git): pyri-cli db export and import, and the variable storage
service's git functions, against the running services. A bare repository in the test's temporary directory is the
"git server" (file:// URLs: the tests have no network)."""

import json
import os
import subprocess

import numpy as np
import pytest
from RobotRaconteur.Client import RRN

import pyri_test_util as util

NAMES = ["xdt_vec", "xdt_text", "xdt_img"]
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Integration Test",
    "GIT_AUTHOR_EMAIL": "it@example.com",
    "GIT_COMMITTER_NAME": "Integration Test",
    "GIT_COMMITTER_EMAIL": "it@example.com",
}


def cli(*args, cwd=None):
    p = subprocess.run(
        [util.console_script("pyri-cli"), "db", *args, "--device-manager-url", util.DEVICE_MANAGER_URL],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=cwd,
        env={**os.environ, **GIT_ENV},
    )
    return p.returncode, p.stdout + p.stderr


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _cleanup(variable_storage):
    for n in NAMES:
        try:
            variable_storage.delete_variable("globals", n)
        except Exception:
            pass


@pytest.fixture
def tree_globals(variable_storage):
    _cleanup(variable_storage)
    img = util.compressed_image(variable_storage, np.full((8, 12, 3), (10, 20, 30), dtype=np.uint8), ".png")
    util.add_global(variable_storage, "xdt_vec", "double[]", np.array([1.0, 2.0, 3.0]))
    util.add_global(variable_storage, "xdt_text", "string", "line 1\nline 2\n")
    util.add_global(variable_storage, "xdt_img", "com.robotraconteur.image.CompressedImage", img, tags=["kind:image"])
    yield variable_storage
    _cleanup(variable_storage)


def set_value(variable_storage, name, value, datatype):
    variable_storage.setf_variable_value("globals", name, util.RR.VarValue(value, datatype))


def test_formats(variable_storage):
    code, text = cli("formats")
    assert code == 0, text
    for f in ("rr-json", "python", "blockly-json", "text", "image"):
        assert f in text, text


def test_export_import_folder(tree_globals, tmp_path):
    vs = tree_globals
    folder = tmp_path / "tree"
    code, text = cli("export", str(folder))
    assert code == 0, text
    root = json.loads((folder / "pyri_database.json").read_text())
    assert root["format"] == "pyri-database-tree"
    assert {p["plugin"] for p in root["plugins"]} >= {"pyri-variable-storage", "pyri-vision"}
    g = folder / "variables" / "globals"
    assert (g / "xdt_vec.json").read_text().splitlines()[4:7] == ["1.0,", "2.0,", "3.0"]
    assert (g / "xdt_text.txt").read_bytes() == b"line 1\nline 2\n"
    assert (g / "xdt_img.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert (g / "xdt_img.image_info.json").is_file()
    meta = json.loads((g / "xdt_img.meta.json").read_text())
    assert meta["payload"]["format"] == "image" and meta["tags"] == ["kind:image"]

    # An unchanged database writes no files
    code, text = cli("export", str(folder))
    assert code == 0 and "0 added, 0 changed, 0 deleted" in text, text

    set_value(vs, "xdt_vec", np.array([5.0]), "double[]")
    vs.delete_variable("globals", "xdt_text")
    sel = ["-s", "globals/xdt_vec", "-s", "globals/xdt_text"]
    code, text = cli("import", str(folder), *sel, "--dry-run")
    assert code == 0 and "Dry run" in text, text
    assert "xdt_text" not in vs.getf_variable_names("globals")
    # A changed entry needs --overwrite: nothing is imported
    code, text = cli("import", str(folder), *sel)
    assert code != 0 and "use --overwrite" in text, text
    assert "xdt_text" not in vs.getf_variable_names("globals")
    code, text = cli("import", str(folder), *sel, "--overwrite")
    assert code == 0 and "Imported" in text, text
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [1.0, 2.0, 3.0])
    assert vs.getf_variable_value("globals", "xdt_text").data == "line 1\nline 2\n"
    # The database is back to the tree: exporting again changes no files (the meta files have no timestamps)
    vs.delete_variable("globals", "xdt_img")
    code, text = cli("import", str(folder), "-s", "variables/globals/xdt_img*")
    assert code == 0, text
    code, text = cli("export", str(folder))
    assert code == 0 and "0 added, 0 changed, 0 deleted" in text, text


def test_export_import_repo(tree_globals, tmp_path):
    vs = tree_globals
    remote = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    code, text = cli("export", "--repo", remote.as_uri(), "-m", "first")
    assert code == 0 and "Pushed" in text, text
    first = git("--git-dir", str(remote), "rev-parse", "main", cwd=tmp_path).strip()
    assert "variables/globals/xdt_vec.json" in git("--git-dir", str(remote), "ls-tree", "-r", "main", cwd=tmp_path)

    set_value(vs, "xdt_vec", np.array([7.0]), "double[]")
    code, text = cli("export", "--repo", remote.as_uri(), "-m", "second")
    assert code == 0 and "Pushed" in text, text
    code, text = cli("import", "--repo", remote.as_uri(), "--ref", first, "-s", "globals/xdt_vec", "--overwrite")
    assert code == 0, text
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [1.0, 2.0, 3.0])


def _settings(repo_git, remote_url, branch="main", lfs=False):
    s = RRN.NewStructure("tech.pyri.git.DatabaseGitSettings", repo_git)
    s.remote_url = remote_url
    s.branch = branch
    s.author_name = "PyRI IT"
    s.author_email = "pyri-it@example.com"
    s.token_username = "pyri"
    s.has_token = False
    s.lfs = lfs
    s.include_timestamps = False
    s.extended = {}
    return s


def test_service_git(tree_globals, tmp_path):
    vs = tree_globals
    # The git functions are the objref "git"
    repo_git = vs.get_git()
    assert RRN.GetObjectType(repo_git) == "tech.pyri.git.DatabaseGit"
    status = repo_git.getf_status()
    assert status.enabled and status.git_found, status.message

    remote = tmp_path / "service_remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    repo_git.setf_settings(_settings(repo_git, remote.as_uri()))
    repo_git.setf_token("not-a-real-token")
    s = repo_git.getf_settings()
    assert s.remote_url == remote.as_uri() and s.has_token
    assert "not-a-real-token" not in repr([getattr(s, f) for f in ("remote_url", "branch", "author_name")])
    repo_git.clear_token()
    assert not repo_git.getf_settings().has_token
    with pytest.raises(Exception, match="user name or token"):
        repo_git.setf_settings(_settings(repo_git, "https://user:secret@example.com/repo.git"))

    r = repo_git.snapshot("IT snapshot 1", True, {})
    assert r.pushed and not r.nothing_to_commit and r.commit
    assert git("--git-dir", str(remote), "rev-parse", "main", cwd=tmp_path).strip() == r.commit
    first = r.commit
    r = repo_git.snapshot("IT snapshot 2", True, {})
    assert r.nothing_to_commit and r.commit == first

    set_value(vs, "xdt_vec", np.array([9.0]), "double[]")
    vs.delete_variable("globals", "xdt_text")
    r = repo_git.snapshot("IT snapshot 3", True, {})
    assert r.pushed and r.commit != first and r.deleted >= 2

    history = repo_git.getf_history(10)
    assert [c.message for c in history[:2]] == ["IT snapshot 3", "IT snapshot 1"]
    assert history[0].author == "PyRI IT"

    # Import from the first commit: a dry run, then only the selected entries
    plan = repo_git.import_commit(first, [], True, False, True, {})
    assert plan.dry_run and not plan.applied
    actions = {e.name: e.action for e in plan.entries if e.table == "variables" and e.device == "globals"}
    assert actions["xdt_vec"] == "changed" and actions["xdt_text"] == "added" and actions["xdt_img"] == "unchanged"
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [9.0])
    r = repo_git.import_commit(first, ["globals/xdt_text"], True, False, False, {})
    assert r.ok and r.applied
    assert vs.getf_variable_value("globals", "xdt_text").data == "line 1\nline 2\n"
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [9.0])
    # The tree has no timestamps: the restored variable's come from the commit that last changed it
    folder = tmp_path / "stamped"
    code, text = cli("export", str(folder), "--include-timestamps")
    assert code == 0, text
    meta = json.loads((folder / "variables" / "globals" / "xdt_text.meta.json").read_text())
    assert meta["updated_by"] == {"name": "PyRI IT", "uuid": None}
    assert meta["created_by"] == {"name": "PyRI IT", "uuid": None}
    # The commit's time (whole seconds), but never before created_on (same second)
    assert meta["updated_on"] == max(int(history[1].time[0]["seconds"]) * 10**9, meta["created_on"])


LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"


def test_service_git_lfs(tree_globals, tmp_path):
    """With the lfs setting, images are stored with git LFS: the commit has a pointer, the remote's LFS storage the
    image, and an import from the commit gets the image back"""
    vs = tree_globals
    repo_git = vs.get_git()
    assert repo_git.getf_status().lfs_found
    remote = tmp_path / "lfs_remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    repo_git.setf_settings(_settings(repo_git, remote.as_uri(), lfs=True))
    try:
        assert repo_git.getf_settings().lfs
        before = vs.getf_variable_value("globals", "xdt_img").data.data.tobytes()
        r = repo_git.snapshot("LFS snapshot", True, {})
        assert r.pushed
        attrs = git("--git-dir", str(remote), "show", "main:.gitattributes", cwd=tmp_path)
        assert "*.png filter=lfs diff=lfs merge=lfs -text" in attrs
        blob = subprocess.run(
            ["git", "--git-dir", str(remote), "show", "main:variables/globals/xdt_img.png"], capture_output=True
        ).stdout
        assert blob.startswith(LFS_POINTER)
        assert list((remote / "lfs" / "objects").rglob("*"))  # the image is in the remote's LFS storage

        vs.delete_variable("globals", "xdt_img")
        res = repo_git.import_commit(r.commit, ["globals/xdt_img"], False, False, False, {})
        assert res.ok and res.applied, [(e.path, e.message) for e in res.entries if e.action == "error"]
        assert vs.getf_variable_value("globals", "xdt_img").data.data.tobytes() == before
    finally:
        repo_git.setf_settings(_settings(repo_git, ""))


def test_cli_repo_lfs(tree_globals, tmp_path):
    vs = tree_globals
    remote = tmp_path / "cli_lfs_remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    code, text = cli("export", "--repo", remote.as_uri(), "--lfs", "-m", "lfs")
    assert code == 0 and "Pushed" in text, text
    blob = subprocess.run(
        ["git", "--git-dir", str(remote), "show", "main:variables/globals/xdt_img.png"], capture_output=True
    ).stdout
    assert blob.startswith(LFS_POINTER)
    before = vs.getf_variable_value("globals", "xdt_img").data.data.tobytes()
    vs.delete_variable("globals", "xdt_img")
    code, text = cli("import", "--repo", remote.as_uri(), "-s", "globals/xdt_img")
    assert code == 0, text
    assert vs.getf_variable_value("globals", "xdt_img").data.data.tobytes() == before


def test_hand_written_tree(variable_storage, tmp_path):
    """A tree another tool wrote, with only the fields import needs: db check, then import into the running service,
    and the JSON Schemas (package data of pyri-common)"""
    from pyri.util import database_tree as dt

    files = {
        "pyri_database.json": {"format": "pyri-database-tree", "format_version": 1},
        "variables/globals/xdt_hand.meta.json": {
            "name": "xdt_hand",
            "device": "globals",
            "datatype": "double[]",
            "payload": {"format": "rr-json", "files": {"main": "xdt_hand.json"}},
        },
        "variables/globals/xdt_hand.json": {"$type": "double[]", "$value": [0.5, 1.5]},
        "variables/globals/xdt_hand_text.meta.json": {
            "name": "xdt_hand_text",
            "device": "globals",
            "datatype": "string",
            "payload": {"format": "text", "files": {"main": "xdt_hand_text.txt"}},
        },
    }
    tree = tmp_path / "tree"
    for path, d in files.items():
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(json.dumps(d))
    (tree / "variables/globals/xdt_hand_text.txt").write_text("from another tool\n")
    for path, d in files.items():
        kind = dt.schema_kind(path)
        assert kind is None or dt.schema(kind)["title"]
    try:
        import jsonschema
    except ImportError:
        jsonschema = None
    if jsonschema is not None:
        for path, d in files.items():
            if dt.schema_kind(path):
                jsonschema.validate(d, dt.schema(dt.schema_kind(path)))

    p = subprocess.run([util.console_script("pyri-cli"), "db", "check", str(tree)], capture_output=True, text=True)
    assert p.returncode == 0 and "OK: 2 entries" in p.stdout, p.stdout + p.stderr
    try:
        code, text = cli("import", str(tree))
        assert code == 0 and "Imported: 2 added" in text, text
        assert list(variable_storage.getf_variable_value("globals", "xdt_hand").data) == [0.5, 1.5]
        assert variable_storage.getf_variable_value("globals", "xdt_hand_text").data == "from another tool\n"
        code, text = cli("import", str(tree))
        assert code == 0 and "2 unchanged" in text, text
    finally:
        for n in ("xdt_hand", "xdt_hand_text"):
            try:
                variable_storage.delete_variable("globals", n)
            except Exception:
                pass


def test_cli_db_git(tree_globals, tmp_path):
    """pyri-cli db git: the service's git (the WebUI's Git dialog) from the command line"""
    vs = tree_globals

    def db_git(*args, stdin=None):
        p = subprocess.run(
            [util.console_script("pyri-cli"), "db", "git", *args, "--device-manager-url", util.DEVICE_MANAGER_URL],
            capture_output=True, text=True, timeout=300, input=stdin,
        )  # fmt: skip
        return p.returncode, p.stdout, p.stderr

    def db_git_json(*args):
        code, out, err = db_git(*args, "--json")
        assert code == 0, err
        return json.loads(out)

    assert db_git_json("status")["git_found"]

    remote = tmp_path / "cli_remote.git"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    s = db_git_json("settings", "--remote-url", remote.as_uri(), "--branch", "main", "--author-name", "PyRI CLI",
                    "--author-email", "cli@example.com", "--no-lfs", "--no-timestamps")  # fmt: skip
    assert s["remote_url"] == remote.as_uri() and s["author_name"] == "PyRI CLI"
    code, _, err = db_git("settings", "--remote-url", "https://user:secret@example.com/repo.git")
    assert code == 1 and "secret" not in db_git_json("settings")["remote_url"]

    code, _, err = db_git("set-token", stdin="not-a-real-token\n")
    assert code == 0, err
    assert db_git_json("settings")["has_token"]
    assert db_git("clear-token")[0] == 0
    assert not db_git_json("settings")["has_token"]

    first = db_git_json("snapshot", "-m", "CLI snapshot 1")
    assert first["pushed"] and first["commit"]
    assert git("--git-dir", str(remote), "rev-parse", "main", cwd=tmp_path).strip() == first["commit"]
    code, out, err = db_git("snapshot", "-m", "CLI snapshot 2")
    assert code == 0 and "Nothing to commit" in out, err

    set_value(vs, "xdt_vec", np.array([9.0]), "double[]")
    second = db_git_json("snapshot", "-m", "CLI snapshot 3", "--no-push")
    assert not second["pushed"] and second["changed"] >= 1
    history = db_git_json("history", "-n", "5")
    assert [c["message"] for c in history[:2]] == ["CLI snapshot 3", "CLI snapshot 1"]
    assert history[0]["author"] == "PyRI CLI"
    code, out, _ = db_git("history")
    assert first["commit"][:10] in out

    # Back to the first snapshot's xdt_vec: refused without --overwrite, then only that entry
    code, out, err = db_git("import", first["commit"][:12], "-s", "globals/xdt_vec", "--dry-run")
    assert code == 1 and "--overwrite" in err and "xdt_vec" in out
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [9.0])
    r = db_git_json("import", first["commit"], "-s", "globals/xdt_vec", "--overwrite")
    assert r["ok"] and r["applied"]
    assert {e["name"]: e["action"] for e in r["entries"]} == {"xdt_vec": "changed"}
    np.testing.assert_array_equal(vs.getf_variable_value("globals", "xdt_vec").data, [1.0, 2.0, 3.0])
