"""Tests for the handling of upload results. Nothing is sent to Garmin."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest
import requests
from garminconnect import GarminConnectConnectionError

import myWhoosh2Garmin as mw2g  # noqa: N813

if TYPE_CHECKING:
    from pathlib import Path

ACCEPTED = {"detailedImportResult": {"uploadId": 1, "successes": [], "failures": []}}
DUPLICATE = {"detailedImportResult": {"failures": [{"messages": [{"code": 202, "content": "Duplicate Activity."}]}]}}
REJECTED = {"detailedImportResult": {"failures": [{"messages": [{"code": 999, "content": "Broken file."}]}]}}


def http_error(status: int, body: object = None) -> GarminConnectConnectionError:
    """Build the error garminconnect raises for an HTTP error status."""
    response = requests.Response()
    response.status_code = status
    response._content = b"<html>" if body is None else json.dumps(body).encode()  # noqa: SLF001
    error = GarminConnectConnectionError(f"API Error {status}")
    error.response = response
    return error


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Run main() with one result per file name and return the exit code."""
    fit_in = tmp_path / "in"
    backup = tmp_path / "backup"
    fit_in.mkdir()
    backup.mkdir()

    def _run(results: dict[str, object]) -> int:
        def send_fit_file(_client: None, file_path: Path) -> object:
            result = next(r for name, r in results.items() if file_path.name.startswith(f"{name}_"))
            if isinstance(result, Exception):
                raise result
            return result

        for name in results:
            (fit_in / f"{name}.fit").write_bytes(b"raw")
        monkeypatch.setattr(mw2g, "send_fit_file", send_fit_file)
        monkeypatch.setattr(mw2g, "authenticate_to_garmin", lambda _args: None)
        monkeypatch.setattr(mw2g, "ensure_packages", lambda: None)
        monkeypatch.setattr(mw2g, "LOG_FILE_PATH", tmp_path / "test.log")
        monkeypatch.setattr(mw2g, "cleanup_fit_file", lambda _source, target: target.write_bytes(b"clean"))
        argv = ["mywhoosh2garmin", "--fit-file-location", str(fit_in), "--backup-location", str(backup)]
        monkeypatch.setattr(sys, "argv", argv)
        try:
            mw2g.main()
        except SystemExit as e:
            return int(e.code or 0)
        return 0

    return _run


@pytest.mark.parametrize(
    "result",
    [ACCEPTED, DUPLICATE, http_error(409, DUPLICATE), http_error(409)],
    ids=["accepted", "duplicate-200", "duplicate-409", "409-without-details"],
)
def test_upload_or_duplicate_moves_file(run, tmp_path: Path, result: object) -> None:  # noqa: ANN001
    """An accepted file and a duplicate are done: the original is moved."""
    assert run({"ride1": result}) == 0
    assert not list((tmp_path / "in").iterdir())
    assert (tmp_path / "backup" / "uploaded" / "ride1.fit").read_bytes() == b"raw"
    assert len(list((tmp_path / "backup").glob("ride1_*.fit"))) == 1


@pytest.mark.parametrize(
    "result",
    [
        http_error(401),
        http_error(412, REJECTED),
        http_error(429),
        http_error(500),
        http_error(409, REJECTED),
        REJECTED,
        requests.ConnectionError("offline"),
    ],
    ids=["401", "412", "429", "500", "409-other-reason", "rejected-200", "offline"],
)
def test_failed_upload_keeps_file(run, tmp_path: Path, result: object) -> None:  # noqa: ANN001
    """Any other error fails the run and leaves the original in place."""
    assert run({"ride1": result}) == 1
    assert (tmp_path / "in" / "ride1.fit").read_bytes() == b"raw"
    assert not list((tmp_path / "backup").rglob("*.fit"))


def test_failed_upload_does_not_stop_other_files(run, tmp_path: Path) -> None:  # noqa: ANN001
    """Only the failed file stays, the others are uploaded and moved."""
    assert run({"ride3": ACCEPTED, "ride2": http_error(500), "ride1": http_error(409, DUPLICATE)}) == 1
    assert [f.name for f in (tmp_path / "in").iterdir()] == ["ride2.fit"]
    assert {f.name for f in (tmp_path / "backup" / "uploaded").iterdir()} == {"ride1.fit", "ride3.fit"}


def test_failed_cleanup_keeps_file(run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """A file that cannot be processed fails the run and is not uploaded."""
    monkeypatch.setattr(mw2g, "generate_new_filename", lambda _fit_file: "missing/ride1.fit")
    assert run({"ride1": ACCEPTED}) == 1
    assert (tmp_path / "in" / "ride1.fit").exists()
