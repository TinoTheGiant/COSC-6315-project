"""The anonymiser's scan must catch what its rewrites miss."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "anonymise", Path(__file__).resolve().parents[1] / "scripts" / "anonymise.py")
anonymise = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(anonymise)


def test_rewrites_remove_every_known_identifier():
    text = ("Tinotenda Kaseke, UTPB, COSC 6315, TinoTheGiant/COSC-6315-project, "
            "kaseke_t87479@utpb.edu, C:\\Users\\tinok\\x, Tino's laptop")
    assert not anonymise.FORBIDDEN.search(anonymise.rewrite(text).encode())


def test_scan_finds_an_identifier_in_text_and_binary(tmp_path):
    (tmp_path / "clean.md").write_text("nothing here")
    assert anonymise.scan(tmp_path) == []
    (tmp_path / "leak.bin").write_bytes(b"\x00\x01Author: Kaseke\x00")
    (tmp_path / "leak.md").write_text("Repository: TinoTheGiant/x")
    hits = anonymise.scan(tmp_path)
    assert len(hits) == 2


def test_palatino_is_not_a_false_positive(tmp_path):
    (tmp_path / "IEEEtran.cls").write_text("% use Palatino as the main text font")
    assert anonymise.scan(tmp_path) == []


def test_scan_looks_inside_zip_files(tmp_path):
    import zipfile
    with zipfile.ZipFile(tmp_path / "model.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("system_info.txt", "user: tinok on Im-Alien " * 20)
    assert len(anonymise.scan(tmp_path)) == 1


def test_a_folder_with_files_is_refused_and_left_alone(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "thesis.txt").write_text("keep me")
    with pytest.raises(SystemExit, match="not empty"):
        anonymise.main(["anonymise.py", str(work)])
    assert [p.name for p in work.iterdir()] == ["thesis.txt"]
    assert (work / "thesis.txt").read_text() == "keep me"


def test_a_file_as_output_is_refused_and_left_alone(tmp_path):
    target = tmp_path / "notes"
    target.write_text("keep me")
    with pytest.raises(SystemExit, match="is a file"):
        anonymise.main(["anonymise.py", str(target)])
    assert target.read_text() == "keep me"


def test_an_existing_archive_is_refused_and_left_alone(tmp_path):
    archive = tmp_path / "copy-v1.0.zip"
    archive.write_bytes(b"keep me")
    with pytest.raises(SystemExit, match="already exists"):
        anonymise.main(["anonymise.py", str(tmp_path / "copy-v1.0")])
    assert archive.read_bytes() == b"keep me"
    assert not (tmp_path / "copy-v1.0").exists()


@pytest.mark.parametrize("exists", [False, True])
def test_a_new_or_empty_folder_is_written_and_archived(tmp_path, monkeypatch, exists):
    monkeypatch.setattr(anonymise, "tracked_files", lambda: ["requirements.txt"])
    out = tmp_path / "copy-v1.0"
    if exists:
        out.mkdir()
    assert anonymise.main(["anonymise.py", str(out)]) == 0
    assert (out / "requirements.txt").is_file()
    assert anonymise.archive_path(out).is_file()
