"""`picframe3 scan` says why a file could not be read (issue #23).

It used to print "47 files could not be read" and ten names.  The reason went
to a debug log that the scan command did not even switch on when the settings
asked for debug logging.
"""

import os

import pytest
from PIL import Image

from picframe3 import cli
from picframe3.library.db import Library
from picframe3.library.scanner import Scanner
from picframe3.media import metadata


def _write(path, data: bytes) -> str:
    with open(path, "wb") as fh:
        fh.write(data)
    return str(path)


def _reason(path) -> str:
    meta, why = metadata.read_with_reason(str(path))
    assert meta is None
    return why


@pytest.mark.parametrize("data, expected", [
    (b"<!DOCTYPE html><html><body>404</body></html>", "web page"),
    (b"%PDF-1.7\n1 0 obj", "PDF document"),
    (b"\x00" * 4096, "copy was probably interrupted"),
    (b"PK\x03\x04" + b"\x00" * 40, "ZIP archive"),
    (b"\x00\x00\x00\x18ftypavif" + b"\x00" * 40, "AVIF"),
    (b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40, "video"),
    (b"\xff\x0a" + b"\x00" * 40, "JPEG XL"),
    (b"ABCDEFGHIJKLMNOP", "41 42 43 44 45 46 47 48"),
])
def test_the_reason_names_what_the_file_really_is(tmp_path, data, expected):
    assert expected in _reason(_write(tmp_path / "x.jpg", data))


def test_a_cut_off_jpeg_is_called_damaged(tmp_path):
    why = _reason(_write(tmp_path / "x.jpg", b"\xff\xd8\xff\xe0" + b"\x01" * 100))
    assert "JPEG" in why and "damaged" in why


def test_heic_under_a_jpg_name_points_to_doctor_without_the_plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "_heif_installed", lambda: False)
    head = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40
    assert "HEIC" in metadata._what_it_is(head)
    assert "doctor" in metadata._what_it_is(head)
    monkeypatch.setattr(metadata, "_heif_installed", lambda: True)
    assert "damaged" in metadata._what_it_is(head)


def test_permission_and_size_reasons(tmp_path):
    path = str(tmp_path / "x.jpg")
    assert "chown" in metadata.why_unreadable(path, PermissionError(13, "denied"))
    assert "megapixels" in metadata.why_unreadable(
        path, Image.DecompressionBombError("too big"))


def test_a_good_picture_has_no_reason(tmp_path):
    path = tmp_path / "ok.jpg"
    Image.new("RGB", (40, 30), "red").save(path)
    meta, why = metadata.read_with_reason(str(path))
    assert meta is not None and why is None
    assert metadata.read(str(path)).width == 40


def test_the_scan_result_carries_the_reasons(tmp_path):
    root = tmp_path / "pics"
    root.mkdir()
    Image.new("RGB", (40, 30), "red").save(root / "ok.jpg")
    page = _write(root / "page.jpg", b"<html>not a picture</html>")
    db = Library(str(tmp_path / "lib.db3"))
    try:
        result = Scanner(db, [str(root)]).scan()
    finally:
        db.close()
    assert result.errors == [page]
    assert "web page" in result.reasons[page]


def _config(tmp_path, root, level="INFO") -> str:
    path = tmp_path / "picframe3.yaml"
    path.write_text(
        "library:\n"
        f"  database: {tmp_path / 'lib.db3'}\n"
        f"  picture_folders: [{root}]\n"
        "logging:\n"
        f"  level: {level}\n")
    return str(path)


def test_scan_lists_every_file_grouped_by_reason(tmp_path, capsys):
    root = tmp_path / "pics"
    root.mkdir()
    for i in range(cli.UNREADABLE_SHOWN + 3):
        _write(root / f"page{i:02d}.jpg", b"<html>gone</html>")
    _write(root / "doc.jpg", b"%PDF-1.4")
    assert cli.main(["-c", _config(tmp_path, root), "scan"]) == 0
    out = capsys.readouterr().out
    assert f"{cli.UNREADABLE_SHOWN + 4} files could not be read" in out
    assert f"{cli.UNREADABLE_SHOWN + 3} × it is a web page" in out
    assert "1 × it is a PDF document" in out
    assert os.path.join(str(root), "doc.jpg") in out
    assert "… and 3 more" in out
    # The bigger group comes first.
    assert out.index("web page") < out.index("PDF document")


def test_scan_honours_debug_logging_from_the_settings(tmp_path, monkeypatch):
    root = tmp_path / "pics"
    root.mkdir()
    levels = []
    monkeypatch.setattr(cli, "setup_logging",
                        lambda level, *a, **k: levels.append(level))
    cli.main(["-c", _config(tmp_path, root, "DEBUG"), "scan"])
    cli.main(["-c", _config(tmp_path, root, "WARNING"), "scan"])
    assert levels == ["DEBUG", "INFO"]
