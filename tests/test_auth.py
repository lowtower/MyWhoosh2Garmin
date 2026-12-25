"""Tests for the Garmin login and upload with garminconnect.

The real garminconnect library runs in these tests. Only its network access is replaced.
"""

from __future__ import annotations

import base64
import json
import sys
import time
from typing import TYPE_CHECKING, Any

import pytest
import requests
from garminconnect.client import Client

import myWhoosh2Garmin as mw

if TYPE_CHECKING:
    from pathlib import Path

PROFILE_PATH = "/userprofile-service/socialProfile"
UPLOAD_PATH = "/upload-service/upload"


def make_jwt(name: str, lifetime: int = 3600) -> str:
    """Build an unsigned access token that garminconnect can read the expiry date from."""

    def encode(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    payload = {"client_id": "TEST", "name": name, "exp": time.time() + lifetime}
    return f"{encode({'alg': 'RS256'})}.{encode(payload)}.signature"


def make_response(status: int, body: object) -> requests.Response:
    """Build a response as the requests library returns it."""
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()  # noqa: SLF001
    return response


class FakeGarmin:
    """Stand-in for the Garmin servers, records every request."""

    def __init__(self) -> None:
        self.valid_tokens: set[str] = set()
        self.api_status = 200
        self.upload_response = make_response(
            200, {"detailedImportResult": {"successes": [{"internalId": 1}], "failures": []}}
        )
        self.refresh_response = make_response(400, {})
        self.refreshed_with: list[str] = []
        self.password_logins: list[tuple[str, str]] = []
        self.uploads: list[bytes] = []

    def request(self, _session: requests.Session, _method: str, url: str, **kwargs: Any) -> requests.Response:
        """Answer an API request."""
        if self.api_status != 200:
            return make_response(self.api_status, {})
        if kwargs["headers"]["Authorization"].removeprefix("Bearer ") not in self.valid_tokens:
            return make_response(401, {"message": "Token is not active"})
        if UPLOAD_PATH in url:
            self.uploads.append(kwargs["files"]["file"][1].read())
            return self.upload_response
        if PROFILE_PATH in url:
            return make_response(200, {"displayName": "rider", "fullName": "Rider", "profileId": 1})
        return make_response(200, {"userData": {"measurementSystem": "metric"}})

    def refresh(self, _client: Client, _url: str, **kwargs: Any) -> requests.Response:
        """Answer a request to the token endpoint."""
        self.refreshed_with.append(kwargs["data"]["refresh_token"])
        return self.refresh_response

    def password_login(self, client: Client, email: str, password: str, **_kwargs: Any) -> tuple[None, None]:
        """Accept a login with username and password."""
        self.password_logins.append((email, password))
        client.di_token = make_jwt("password")
        client.di_refresh_token = "refresh-password"
        client.di_client_id = "TEST"
        self.valid_tokens.add(client.di_token)
        return None, None


@pytest.fixture
def garmin(monkeypatch: pytest.MonkeyPatch) -> FakeGarmin:
    """Replace the network access of garminconnect."""
    fake = FakeGarmin()
    for name in ("GARMINTOKENS", "GARMIN_USERNAME", "GARMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(requests.Session, "request", lambda *a, **kw: fake.request(*a, **kw))
    monkeypatch.setattr(Client, "_http_post", lambda *a, **kw: fake.refresh(*a, **kw))
    monkeypatch.setattr(Client, "login", lambda *a, **kw: fake.password_login(*a, **kw))
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    return fake


@pytest.fixture
def token_store(tmp_path: Path) -> Path:
    """Directory for the tokens."""
    return tmp_path / "tokens"


def save_tokens(token_store: Path, access_token: str) -> None:
    """Save tokens of an earlier session."""
    token_store.mkdir()
    tokens = {"di_token": access_token, "di_refresh_token": "refresh-old", "di_client_id": "TEST"}
    (token_store / "garmin_tokens.json").write_text(json.dumps(tokens))


def read_tokens(token_store: Path) -> dict:
    """Read the saved tokens."""
    return json.loads((token_store / "garmin_tokens.json").read_text())


def credentials(token_store: Path) -> dict:
    """Command line arguments with username and password."""
    return {"token_store": str(token_store), "garmin_username": "user", "garmin_password": "secret"}


def test_garth_is_not_used() -> None:
    """Neither the script nor garminconnect loads garth."""
    assert "garth" not in sys.modules


def test_saved_tokens_are_enough_for_login_and_upload(garmin: FakeGarmin, token_store: Path, tmp_path: Path) -> None:
    """Valid tokens need no password, the .fit file arrives unchanged."""
    token = make_jwt("valid")
    garmin.valid_tokens.add(token)
    save_tokens(token_store, token)
    fit_file = tmp_path / "ride.fit"
    fit_file.write_bytes(b"fit content")

    client = mw.authenticate_to_garmin({"token_store": str(token_store)})
    mw.upload_fit_file_to_garmin(client, fit_file)

    assert garmin.uploads == [b"fit content"]
    assert garmin.password_logins == []
    assert garmin.refreshed_with == []


@pytest.mark.parametrize(
    ("status", "code", "content"),
    [(409, 202, "Duplicate Activity."), (500, 1, "Server error")],
)
def test_upload_errors_keep_their_http_response(
    garmin: FakeGarmin, token_store: Path, tmp_path: Path, status: int, code: int, content: str
) -> None:
    """A duplicate is recognized through the real upload_activity(), any other error is raised."""
    token = make_jwt("valid")
    garmin.valid_tokens.add(token)
    save_tokens(token_store, token)
    fit_file = tmp_path / "ride.fit"
    fit_file.write_bytes(b"fit content")
    messages = [{"code": code, "content": content}]
    garmin.upload_response = make_response(status, {"detailedImportResult": {"failures": [{"messages": messages}]}})
    client = mw.authenticate_to_garmin({"token_store": str(token_store)})

    if status == mw.HTTP_CONFLICT:
        mw.upload_fit_file_to_garmin(client, fit_file)
    else:
        with pytest.raises(mw.UploadError, match="HTTP status 500"):
            mw.upload_fit_file_to_garmin(client, fit_file)

    assert garmin.uploads == [b"fit content"]


def test_expired_token_is_refreshed_and_saved(garmin: FakeGarmin, token_store: Path) -> None:
    """Garmin replaces the refresh token too, so both new tokens have to be saved."""
    save_tokens(token_store, make_jwt("expired", lifetime=-60))
    new_token = make_jwt("new")
    garmin.valid_tokens.add(new_token)
    garmin.refresh_response = make_response(200, {"access_token": new_token, "refresh_token": "refresh-new"})

    mw.authenticate_to_garmin({"token_store": str(token_store)})

    assert garmin.refreshed_with == ["refresh-old"]
    assert garmin.password_logins == []
    assert read_tokens(token_store)["di_token"] == new_token
    assert read_tokens(token_store)["di_refresh_token"] == "refresh-new"


def test_first_login_saves_tokens(garmin: FakeGarmin, token_store: Path) -> None:
    """Without tokens the credentials are used once and the tokens are saved."""
    mw.authenticate_to_garmin(credentials(token_store))

    assert garmin.password_logins == [("user", "secret")]
    assert read_tokens(token_store)["di_refresh_token"] == "refresh-password"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({}, ("env-user", "env-secret")),
        ({"garmin_username": "user", "garmin_password": "secret"}, ("user", "secret")),
    ],
    ids=["environment", "arguments-win"],
)
def test_credentials_from_environment(
    garmin: FakeGarmin,
    token_store: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict,
    expected: tuple[str, str],
) -> None:
    """The password does not have to be a command line argument."""
    monkeypatch.setenv("GARMIN_USERNAME", "env-user")
    monkeypatch.setenv("GARMIN_PASSWORD", "env-secret")

    mw.authenticate_to_garmin({"token_store": str(token_store), **arguments})

    assert garmin.password_logins == [expected]


def test_rejected_tokens_fall_back_to_credentials(garmin: FakeGarmin, token_store: Path) -> None:
    """Tokens Garmin does not accept are replaced by a new login."""
    save_tokens(token_store, make_jwt("revoked"))

    mw.authenticate_to_garmin(credentials(token_store))

    assert garmin.password_logins == [("user", "secret")]
    assert read_tokens(token_store)["di_refresh_token"] == "refresh-password"


def test_rejected_tokens_without_credentials_fail(garmin: FakeGarmin, token_store: Path) -> None:
    """In GitHub Actions nobody can answer a prompt, the script has to fail instead."""
    save_tokens(token_store, make_jwt("revoked"))

    with pytest.raises(SystemExit) as error:
        mw.authenticate_to_garmin({"token_store": str(token_store)})

    assert error.value.code == 1
    assert garmin.password_logins == []


@pytest.mark.parametrize("status", [429, 503])
def test_password_is_not_sent_when_garmin_is_unavailable(garmin: FakeGarmin, token_store: Path, status: int) -> None:
    """An outage or a rate limit says nothing about the tokens."""
    save_tokens(token_store, make_jwt("valid"))
    garmin.api_status = status

    with pytest.raises(SystemExit) as error:
        mw.authenticate_to_garmin(credentials(token_store))

    assert error.value.code == 1
    assert garmin.password_logins == []


def test_login_only_uploads_nothing(garmin: FakeGarmin, token_store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--login-only needs no .fit file and does not convert or upload."""
    token = make_jwt("valid")
    garmin.valid_tokens.add(token)
    save_tokens(token_store, token)
    monkeypatch.setattr(sys, "argv", ["mywhoosh2garmin", "--login-only", "--token-store", str(token_store)])
    monkeypatch.setattr(mw, "ensure_packages", lambda: None)
    monkeypatch.setattr(mw, "LOG_FILE_PATH", token_store.parent / "test.log")
    monkeypatch.setattr(mw, "process_fit_files", lambda *_args: pytest.fail("must not convert"))

    mw.main()

    assert garmin.uploads == []


@pytest.mark.parametrize(
    ("arguments", "missing"),
    [
        ([], "--fit-file-location, --backup-location"),
        (["--backup-location", "backup"], "--fit-file-location"),
        (["--fit-file-location", "in"], "--backup-location"),
    ],
    ids=["both", "fit-file-location", "backup-location"],
)
def test_locations_are_required_without_login_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], arguments: list[str], missing: str
) -> None:
    """The conversion needs to know where the files are and where to keep them."""
    monkeypatch.setattr(sys, "argv", ["mywhoosh2garmin", *arguments])

    with pytest.raises(SystemExit):
        mw.parse_arguments()

    assert capsys.readouterr().err.endswith(f"the following arguments are required: {missing}\n")
