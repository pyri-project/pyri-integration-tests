"""pyri-cli globals export and import, against the running services"""

import json
import subprocess

import numpy as np

import pyri_test_util as util

NAMES = ["xg_vec", "xg_mat", "xg_text", "xg_count"]


def cli(*args):
    p = subprocess.run(
        [util.console_script("pyri-cli"), "globals", *args, "--device-manager-url", util.DEVICE_MANAGER_URL],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return p.returncode, p.stdout + p.stderr


def _cleanup(variable_storage, names):
    for n in names:
        try:
            variable_storage.delete_variable("globals", n)
        except Exception:
            pass


def test_globals_formats(variable_storage):
    code, text = cli("formats")
    assert code == 0, text
    for f in ("rr-json", "rr-json-b64", "txt", "csv"):
        assert f in text


def test_globals_json_round_trip(variable_storage, tmp_path):
    vec = np.array([1 / 3, 2.0, -1e-300])
    mat = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]])
    try:
        util.add_global(variable_storage, "xg_vec", "double[]", vec)
        util.add_global(variable_storage, "xg_mat", "double[*]", mat)
        util.add_global(variable_storage, "xg_text", "string", "hello\nworld")
        util.add_global(variable_storage, "xg_count", "int32", np.array([7], dtype=np.int32))
        names = [a for n in NAMES for a in ("--name", n)]
        for b64 in (False, True):
            f = tmp_path / f"globals{'_b64' if b64 else ''}.json"
            code, text = cli("export", str(f), *names, *(["--b64"] if b64 else []))
            assert code == 0, text
            doc = json.loads(f.read_text())
            assert doc["$type"] == "varvalue{string}" and set(doc["$value"]) == set(NAMES)
            assert doc["$value"]["xg_count"]["$type"] == "int32"
            assert ("$b64value" in doc["$value"]["xg_vec"]) == b64

            # Everything exists: skipped
            code, text = cli("import", str(f))
            assert code == 0 and "skipped 4" in text, text
            _cleanup(variable_storage, NAMES)
            code, text = cli("import", str(f), "--dry-run")
            assert code == 0 and "Would add 4" in text, text
            assert "xg_vec" not in variable_storage.getf_variable_names("globals")
            code, text = cli("import", str(f))
            assert code == 0 and "Added 4" in text, text
            np.testing.assert_array_equal(variable_storage.getf_variable_value("globals", "xg_vec").data, vec)
            np.testing.assert_array_equal(variable_storage.getf_variable_value("globals", "xg_mat").data, mat)
            assert variable_storage.getf_variable_value("globals", "xg_text").data == "hello\nworld"
            assert variable_storage.getf_variable_info("globals", "xg_count").datatype == "int32"
    finally:
        _cleanup(variable_storage, NAMES)


def test_globals_csv(variable_storage, tmp_path):
    try:
        util.add_global(variable_storage, "xg_mat", "double[*]", np.array([[1.5, 2.0], [3.0, 4.0]]))
        f = tmp_path / "m.csv"
        code, text = cli("export", str(f), "--name", "xg_mat")
        assert code == 0, text
        assert f.read_text() == "1.5,2.0\n3.0,4.0\n"
        code, text = cli("import", str(f), "--as", "xg_vec")
        assert code == 1 and "--type" in text, text
        code, text = cli("import", str(f), "--as", "xg_vec", "--type", "int32[*]")
        assert code == 1 and "integer" in text, text
        f.write_text("1,2\n3,4\n")
        code, text = cli("import", str(f), "--as", "xg_vec", "--type", "int32[*]")
        assert code == 0, text
        v = variable_storage.getf_variable_value("globals", "xg_vec").data
        assert v.dtype == np.int32 and v.tolist() == [[1, 2], [3, 4]]
    finally:
        _cleanup(variable_storage, NAMES)


def test_globals_image_files(variable_storage, tmp_path):
    """pyri-vision's PNG and JPEG formats: an image global out as a file, and back"""
    import cv2

    arr = np.zeros((30, 50, 3), dtype=np.uint8)
    arr[:15, :, 2] = 255
    names = ["xg_img", "xg_img2", "xg_img3"]
    try:
        code, text = cli("formats", "--type", "com.robotraconteur.image.CompressedImage")
        assert code == 0 and "png" in text and "jpeg" in text and "csv" not in text, text
        img = util.compressed_image(variable_storage, arr, ".png")
        util.add_global(
            variable_storage, "xg_img", "com.robotraconteur.image.CompressedImage", img, tags=["kind:image"]
        )

        # The stored PNG, unchanged
        f = tmp_path / "img.png"
        code, text = cli("export", str(f), "--name", "xg_img")
        assert code == 0, text
        assert f.read_bytes() == img.data.tobytes()
        # As JPEG: encoded again
        j = tmp_path / "img.jpg"
        code, text = cli("export", str(j), "--name", "xg_img")
        assert code == 0, text
        assert j.read_bytes()[:3] == b"\xff\xd8\xff"
        assert cv2.imdecode(np.frombuffer(j.read_bytes(), np.uint8), cv2.IMREAD_COLOR).shape == (30, 50, 3)

        code, text = cli("import", str(f), "--as", "xg_img2")
        assert code == 0 and "Added 1" in text, text
        info = variable_storage.getf_variable_info("globals", "xg_img2")
        assert info.datatype == "com.robotraconteur.image.CompressedImage" and "kind:image" in info.tags
        v = variable_storage.getf_variable_value("globals", "xg_img2").data
        assert (v.image_info.width, v.image_info.height) == (50, 30)
        assert v.data.tobytes() == img.data.tobytes()

        # Uncompressed
        code, text = cli("import", str(j), "--as", "xg_img3", "--type", "com.robotraconteur.image.Image")
        assert code == 0 and "Added 1" in text, text
        v = variable_storage.getf_variable_value("globals", "xg_img3").data
        assert (v.image_info.width, v.image_info.height) == (50, 30) and len(v.data) == 30 * 50 * 3

        bad = tmp_path / "bad.png"
        bad.write_bytes(b"not an image")
        code, text = cli("import", str(bad), "--as", "xg_img3", "--overwrite")
        assert code == 1 and "PNG" in text, text
    finally:
        _cleanup(variable_storage, names)
