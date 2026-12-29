#!/usr/bin/env python3
"""Script name: myWhoosh2Garmin.py

Usage: "python3 myWhoosh2Garmin.py"
Description:    Checks for MyNewActivity-<myWhooshVersion>.fit
                Adds avg power and heartrate
                Removes temperature
                Completes laps, end times and device info
                Creates backup for the file with a timestamp as a suffix
Credits:        garminconnect by cyberjunky - for authenticating and
                uploading with Garmin Connect.
                https://github.com/cyberjunky/python-garminconnect
                Fit_tool by mtucker - for parsing the fit file.
                https://bitbucket.org/stagescycling/python_fit_tool.git/src
                mw2gc by embeddedc - used as an example to fix the avg's.
                https://github.com/embeddedc/mw2gc
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import tkinter as tk
from datetime import datetime, timedelta
from getpass import getpass
from importlib.util import find_spec
from pathlib import Path
from tkinter import filedialog
from typing import TYPE_CHECKING

from tzlocal import get_localzone

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fit_tool.data_message import DataMessage

SCRIPT_DIR = Path(__file__).resolve().parent
LOG_FILE_PATH = SCRIPT_DIR / "myWhoosh2Garmin.log"
JSON_FILE_PATH = SCRIPT_DIR / "backup_path.json"

INSTALLED_PACKAGES_FILE = SCRIPT_DIR / "installed_packages.json"

TOKENS_PATH = SCRIPT_DIR / ".garminconnect"
FILE_DIALOG_TITLE = "MyWhoosh2Garmin"
# Fix for https://github.com/JayQueue/MyWhoosh2Garmin/issues/2
MYWHOOSH_PREFIX_WINDOWS = "MyWhooshTechnologyService."

HTTP_CONFLICT = 409
# Message code Garmin uses in its import answer for an activity that already exists
DUPLICATE_MESSAGE_CODE = 202

# Device written to the cleaned file
#   Garmin Edge 1000: product_id: 1836
#   Garmin Edge 1030: product_id: 2713
#   Garmin Edge 1040: product_id: 3843
#   Garmin Edge 1050: product_id: 4440
GARMIN_MANUFACTURER_ID = 1
GARMIN_PRODUCT_ID = 4440

# Seconds between the Unix epoch and the FIT epoch (1989-12-31T00:00:00Z)
FIT_EPOCH_OFFSET = 631065600
# Range of UTC offsets in use worldwide, in seconds
MIN_UTC_OFFSET = -12 * 3600
MAX_UTC_OFFSET = 14 * 3600

logger = logging.getLogger(__name__)


class UploadError(Exception):
    """Raised when Garmin Connect did not accept an uploaded file."""


# Check for 'garminconnect'
if find_spec("garminconnect"):
    from garminconnect import (
        Garmin,
        GarminConnectAuthenticationError,
        GarminConnectConnectionError,
        GarminConnectTooManyRequestsError,
    )
else:
    logger.warning("Optional dependency 'garminconnect' is not installed.")

# Check for 'fit_tool'
if find_spec("fit_tool") is not None:
    from fit_tool.fit_file import FitFile
    from fit_tool.fit_file_builder import FitFileBuilder
    from fit_tool.profile.messages.activity_message import ActivityMessage
    from fit_tool.profile.messages.device_info_message import DeviceInfoMessage
    from fit_tool.profile.messages.file_creator_message import FileCreatorMessage
    from fit_tool.profile.messages.file_id_message import FileIdMessage
    from fit_tool.profile.messages.lap_message import LapMessage
    from fit_tool.profile.messages.record_message import (
        RecordMessage,
        RecordTemperatureField,
    )
    from fit_tool.profile.messages.session_message import SessionMessage
    from fit_tool.profile.profile_type import SourceType
else:
    logger.warning("Optional dependency 'fit_tool' is not installed.")


def setup_logging(level: int = logging.DEBUG) -> logging.Logger:
    """Set up logging configuration."""
    logging.basicConfig(level=level, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    my_logger = logging.getLogger(__name__)
    my_logger.setLevel(level)
    file_handler = logging.FileHandler(LOG_FILE_PATH)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    file_handler.setFormatter(formatter)
    my_logger.addHandler(file_handler)
    # urllib3 logs request URLs, which carry a login ticket during authentication
    logging.getLogger("urllib3").setLevel(max(level, logging.INFO))
    return my_logger


def load_installed_packages() -> set:
    """Load the set of installed packages from a JSON file."""
    if INSTALLED_PACKAGES_FILE.exists():
        with INSTALLED_PACKAGES_FILE.open("r") as f:
            return set(json.load(f))
    return set()


def save_installed_packages(installed_packages: set) -> None:
    """Save the set of installed packages to a JSON file."""
    with INSTALLED_PACKAGES_FILE.open("w") as f:
        json.dump(list(installed_packages), f)


def get_pip_command() -> list | None:
    """Return the pip command if pip is available."""
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError:
        return None
    return [sys.executable, "-m", "pip"]


def install_package(package: str) -> None:
    """Install the specified package using pip."""
    pip_command = get_pip_command()
    if pip_command:
        try:
            msg = f"Installing missing package: {package}."
            logger.info(msg)
            subprocess.check_call([*pip_command, "install", package])
        except subprocess.CalledProcessError as e:
            msg = f"Error installing < {package} >: {e}."
            logger.exception(msg)
    else:
        logger.debug("pip is not available. Unable to install packages.")


def ensure_packages() -> None:
    """Ensure all required packages are installed and tracked."""
    required_packages = ["garminconnect", "fit_tool"]
    installed_packages = load_installed_packages()

    for package in required_packages:
        if package in installed_packages:
            msg = f"Package < {package} > is already tracked as installed."
            logger.info(msg)
            continue

        if not importlib.util.find_spec(package):
            msg = f"Package < {package} > not found. Attempting to install..."
            logger.info(msg)
            install_package(package)
        try:
            __import__(package)
            msg = f"Successfully imported < {package} >."
            logger.info(msg)
            installed_packages.add(package)
        except ModuleNotFoundError:
            msg = f"Failed to import < {package} > even after installation."
            logger.exception(msg)

    save_installed_packages(installed_packages)


# type: ignore[return]
def get_fitfile_location() -> Path | None:
    """Get the location of the FIT file directory based on the operating system.

    Returns:
        Path: The path to the FIT file directory.

    Raises:
        RuntimeError: If the operating system is unsupported.
        SystemExit: If the target path does not exist.

    """
    if os.name == "posix":  # macOS and Linux
        target_path = (
            Path.home()
            / "Library"
            / "Containers"
            / "com.whoosh.whooshgame"
            / "Data"
            / "Library"
            / "Application Support"
            / "Epic"
            / "MyWhoosh"
            / "Content"
            / "Data"
        )
        if target_path.is_dir():
            return target_path
        msg = f"Target path < {target_path} > does not exist. Check your MyWhoosh installation."
        logger.error(msg)
        sys.exit(1)
    elif os.name == "nt":  # Windows
        try:
            base_path = Path.home() / "AppData" / "Local" / "Packages"
            for directory in base_path.iterdir():
                if directory.is_dir() and directory.name.startswith(MYWHOOSH_PREFIX_WINDOWS):
                    target_path = directory / "LocalCache" / "Local" / "MyWhoosh" / "Content" / "Data"
            if target_path.is_dir():
                return target_path
            msg = f"No valid MyWhoosh directory found in < {target_path} >."
            raise FileNotFoundError(msg)
        except FileNotFoundError as e:
            msg = f"File was not found: {e}"
            logger.exception(msg)
        except PermissionError as e:
            msg = f"Permission denied: {e}"
            logger.exception(msg)
        except Exception as e:
            msg = f"Unexpected error: {e}"
            logger.exception(msg)
    else:
        logger.error("Unsupported OS")
        return Path()


def get_backup_path(args: dict) -> Path | None:
    """Check if a backup path already exists in a JSON file.

    This function checks if a backup path already exists in a JSON file.
    If it does, it returns the stored path. If the file does not exist,
    it prompts the user to select a directory via a file dialog, saves
    the selected path to the JSON file, and returns it.

    Args:
        args (dict): command line arguments, optionally containing username and password

    Returns:
        str or None: The selected backup path or None if no path was selected.

    """
    json_file = JSON_FILE_PATH
    if args.get("backup_location"):
        backup_path = Path.cwd() / args["backup_location"]
        if backup_path.is_dir():
            msg = f"Using backup path from command line: < {backup_path} >."
            logger.info(msg)
            with json_file.open("w") as f:
                json.dump({"backup_path": backup_path.name}, f)
            msg = f"Backup path saved to < {json_file} >."
            logger.info(msg)
            return Path(backup_path)
    else:
        if json_file.is_file():
            with json_file.open("r") as f:
                backup_path = Path(json.load(f).get("backup_path"))
            if backup_path and backup_path.is_dir():
                msg = f"Using backup path from JSON: < {backup_path} >."
                logger.info(msg)
                return Path(backup_path)
            logger.error("Invalid backup path stored in JSON.")
            sys.exit(1)
        else:
            root = tk.Tk()
            root.withdraw()
            backup_path = filedialog.askdirectory(title=f"Select {FILE_DIALOG_TITLE} Backup Directory")
            if not backup_path:
                logger.info("No directory selected, exiting.")
                return Path()
            with json_file.open("w") as f:
                json.dump({"backup_path": backup_path}, f)
            msg = f"Backup path saved to < {json_file} >."
            logger.info(msg)
    return Path(backup_path)


def get_credentials_for_garmin(args: dict) -> tuple[str, str]:
    """Take Garmin credentials from the command line arguments, the environment or prompt the user for them.

    Args:
        args (dict): command line arguments, optionally containing username and password

    Returns:
        tuple: username and password

    Exits:
        Exits with status 1 if there are no credentials and nobody to ask for them.

    """
    username = args.get("garmin_username") or os.environ.get("GARMIN_USERNAME")
    password = args.get("garmin_password") or os.environ.get("GARMIN_PASSWORD")
    if username and password:
        return username, password
    if not sys.stdin.isatty():
        logger.error("No valid Garmin tokens and no credentials available. Create new tokens with --login-only.")
        sys.exit(1)
    return input("Username: "), getpass("Password: ")


def prompt_for_mfa_code() -> str:
    """Ask the user for the code Garmin sends when two-factor authentication is enabled."""
    return input("Garmin MFA code: ").strip()


def resume_garmin_session(token_store: Path) -> Garmin | None:
    """Log in with the tokens of an earlier session.

    Args:
        token_store (Path): directory or .json file with the saved tokens

    Returns:
        Garmin: the authenticated client or None if Garmin does not accept the tokens (any more)

    """
    client = Garmin()
    try:
        client.login(str(token_store))
    except GarminConnectAuthenticationError as e:
        msg = f"Saved tokens are not usable: {e}"
        logger.info(msg)
        return None
    return client


def login_with_credentials(args: dict, token_store: Path) -> Garmin:
    """Log in with username and password and save the new tokens.

    Args:
        args (dict): command line arguments, optionally containing username and password
        token_store (Path): directory or .json file to save the tokens to

    Returns:
        Garmin: the authenticated client

    """
    username, password = get_credentials_for_garmin(args)
    logger.info("Authenticating...")
    # Without a terminal nobody can enter an MFA code, garminconnect then stops with a clear error.
    client = Garmin(username, password, prompt_mfa=prompt_for_mfa_code if sys.stdin.isatty() else None)
    client.login(str(token_store))
    if client.client.di_refresh_token:
        # login() ignores errors when saving the tokens, this call does not
        client.client.dump(str(token_store))
    else:
        logger.warning("Garmin did not issue a refresh token. The next run has to log in again.")
    return client


def authenticate_to_garmin(args: dict) -> Garmin:
    """Authenticate the user to Garmin

    Resume the session from saved tokens. Without usable tokens, log in with the credentials
    from the command line or prompt for them. A password is only sent if Garmin rejected the
    tokens, not if Garmin is unreachable or limits the number of requests.

    Args:
        args (dict): command line arguments, optionally containing username, password and token store

    Returns:
        Garmin: the authenticated client

    Exits:
        Exits with status 1 if authentication fails.

    """
    token_store = Path(args.get("token_store") or TOKENS_PATH)
    try:
        client = resume_garmin_session(token_store) or login_with_credentials(args, token_store)
    except GarminConnectAuthenticationError as e:
        msg = f"Garmin rejected the login: {e}"
        logger.error(msg)  # noqa: TRY400
        sys.exit(1)
    except GarminConnectTooManyRequestsError as e:
        msg = f"Garmin limits login attempts at the moment, try again later: {e}"
        logger.error(msg)  # noqa: TRY400
        sys.exit(1)
    except (GarminConnectConnectionError, OSError) as e:
        msg = f"Authentication error: {e}"
        logger.error(msg)  # noqa: TRY400
        sys.exit(1)
    logger.info("Successfully authenticated!")
    return client


def calculate_avg(values: Sequence[float | int]) -> float:
    """Calculate the average of a list of values, returning 0 if the list is empty.

    Args:
        values (Sequence[float | int]): The list of values to average.

    Returns:
        float: The average value or 0 if the list is empty.

    """
    return sum(values) / len(values) if values else 0.0


def append_value(values: list[int], message: object, field_name: str) -> None:
    """Appends a value to the 'values' list based on a field from 'message'.

    Args:
        values (List[int]): The list to append the value to.
        message (object): The object that holds the field value.
        field_name (str): The name of the field to retrieve from the message.

    Returns:
        None

    """
    value = getattr(message, field_name, None)
    values.append(value or 0)


def reset_values() -> tuple[list[int], list[int], list[int]]:
    """Resets and returns three empty lists for cadence, power and heart rate values.

    Returns:
        tuple: A tuple containing three empty lists
        (cadence, power, and heart rate).

    """
    return [], [], []


def set_field(message: DataMessage, field_name: str, value: float) -> None:
    """Set a field of a message, even if the message definition in the source file lacks it.

    Args:
        message (DataMessage): The message to modify.
        field_name (str): The name of the field to set.
        value (float): The value to set.

    Returns:
        None

    """
    field = message.get_field_by_name(field_name)
    if not field.is_valid():
        # fit_tool refuses to add a value to a field that is not part of the source definition
        field.growable = True
        # and drops the field on writing, unless the builder creates a new definition
        message.definition_message = None
    setattr(message, field_name, value)


def get_end_time(message: LapMessage | SessionMessage) -> int:
    """Return the end time of a lap or session.

    MyWhoosh writes the start time to the session timestamp, so the end is derived from the duration if it is later.

    Args:
        message (LapMessage | SessionMessage): The lap or session message.

    Returns:
        int: The end time in milliseconds since the Unix epoch.

    """
    duration = round((message.total_elapsed_time or 0) * 1000)
    return max(message.timestamp or 0, (message.start_time or 0) + duration)


def fill_lap(lap: LapMessage, records: list[RecordMessage], session: SessionMessage | None) -> None:
    """Add missing summary values to a lap, existing values are kept.

    Args:
        lap (LapMessage): The lap to complete.
        records (list[RecordMessage]): All records of the file.
        session (SessionMessage | None): The session, if the lap covers it completely.

    Returns:
        None

    """
    if lap.start_time is None:
        return
    end_time = get_end_time(lap)
    lap_records = [record for record in records if lap.start_time <= record.timestamp < end_time]
    summary: dict[str, float | None] = {}

    for field_name in ("heart_rate", "cadence", "power", "speed"):
        values = [value for record in lap_records if (value := getattr(record, field_name)) is not None]
        if values:
            summary[f"max_{field_name}"] = max(values)
            if field_name != "speed":
                summary[f"avg_{field_name}"] = int(calculate_avg(values))

    # the distance of a record is accumulated since the start of the activity
    distances = [record.distance for record in lap_records if record.distance is not None]
    if distances:
        previous = [r.distance for r in records if r.timestamp < lap.start_time and r.distance is not None]
        summary["total_distance"] = distances[-1] - (previous[-1] if previous else 0)
        if lap.total_timer_time:
            distance = lap.total_distance or summary["total_distance"]
            summary["avg_speed"] = distance / lap.total_timer_time

    if session:
        summary["total_calories"] = session.total_calories
        summary["total_ascent"] = session.total_ascent

    for field_name, value in summary.items():
        if value is not None and getattr(lap, field_name) is None:
            set_field(lap, field_name, value)


def fix_activity_time(activity: ActivityMessage, end_time: int) -> None:
    """Set the end time of the activity and replace an implausible local time.

    MyWhoosh writes either the local time based on the Unix epoch instead of the FIT epoch or a duration.
    The time zone of the ride is not part of the file, so the time zone of the system is used.

    Args:
        activity (ActivityMessage): The activity to correct.
        end_time (int): The end time of the last session in milliseconds since the Unix epoch.

    Returns:
        None

    """
    end_time = max(activity.timestamp or 0, end_time)
    set_field(activity, "timestamp", end_time)

    utc_seconds = end_time // 1000
    fit_seconds = utc_seconds - FIT_EPOCH_OFFSET
    local_timestamp = activity.local_timestamp
    if local_timestamp is None or not MIN_UTC_OFFSET <= local_timestamp - fit_seconds <= MAX_UTC_OFFSET:
        utc_offset = datetime.fromtimestamp(utc_seconds, tz=get_localzone()).utcoffset() or timedelta()
        set_field(activity, "local_timestamp", fit_seconds + int(utc_offset.total_seconds()))


def create_device_info(
    timestamp: int, file_id: FileIdMessage | None, file_creator: FileCreatorMessage | None
) -> DeviceInfoMessage:
    """Create the device info for the device that is written to the file id.

    Args:
        timestamp (int): The time of the message in milliseconds since the Unix epoch.
        file_id (FileIdMessage | None): The file id, source of the serial number.
        file_creator (FileCreatorMessage | None): The file creator, source of the software version.

    Returns:
        DeviceInfoMessage: The device info message.

    """
    device_info = DeviceInfoMessage()
    device_info.timestamp = timestamp
    device_info.device_index = 0  # creator of the file
    device_info.source_type = SourceType.LOCAL
    device_info.manufacturer = GARMIN_MANUFACTURER_ID
    device_info.product = GARMIN_PRODUCT_ID
    if file_id and file_id.serial_number:
        device_info.serial_number = file_id.serial_number
    if file_creator and file_creator.software_version:
        # same version, but the device info field is scaled by 100
        device_info.software_version = file_creator.software_version / 100
    return device_info


def cleanup_fit_file(fit_file_path: Path, new_file_path: Path) -> None:
    """Clean up the FIT file by processing and removing unnecessary fields.

    Clean up the FIT file by processing and removing unnecessary fields.
    Also, calculate average values for cadence, power, and heart rate, complete the laps,
    correct the end times and add the device info.

    Args:
        fit_file_path (Path): The path to the input FIT file.
        new_file_path (Path): The path to save the processed FIT file.

    Returns:
        None

    """
    builder = FitFileBuilder()
    fit_file = FitFile.from_file(str(fit_file_path))
    cadence_values, power_values, heart_rate_values = reset_values()

    messages = [record.message for record in fit_file.records]
    records = [message for message in messages if isinstance(message, RecordMessage) and message.timestamp]
    laps = [message for message in messages if isinstance(message, LapMessage)]
    sessions = [message for message in messages if isinstance(message, SessionMessage)]
    file_id = next((message for message in messages if isinstance(message, FileIdMessage)), None)
    file_creator = next((message for message in messages if isinstance(message, FileCreatorMessage)), None)
    has_device_info = any(isinstance(message, DeviceInfoMessage) for message in messages)
    # calories and ascent are only known for the session
    single_session = sessions[0] if len(sessions) == len(laps) == 1 else None

    for message in messages:
        if isinstance(message, LapMessage):
            fill_lap(message, records, single_session)
        if isinstance(message, RecordMessage):
            if not has_device_info:
                builder.add(create_device_info(message.timestamp, file_id, file_creator))
                has_device_info = True
            message.remove_field(RecordTemperatureField.ID)
            append_value(cadence_values, message, "cadence")
            append_value(power_values, message, "power")
            append_value(heart_rate_values, message, "heart_rate")
        if isinstance(message, SessionMessage):
            averages: dict[str, float] = {
                "avg_cadence": int(calculate_avg(cadence_values)),
                "avg_power": int(calculate_avg(power_values)),
                "avg_heart_rate": int(calculate_avg(heart_rate_values)),
            }
            if message.total_distance and message.total_timer_time:
                averages["avg_speed"] = message.total_distance / message.total_timer_time
            for field_name, value in averages.items():
                if value and not getattr(message, field_name):
                    set_field(message, field_name, value)
            set_field(message, "timestamp", get_end_time(message))
            cadence_values, power_values, heart_rate_values = reset_values()
        if isinstance(message, ActivityMessage) and sessions:
            fix_activity_time(message, max(get_end_time(session) for session in sessions))
        if isinstance(message, FileIdMessage):
            # Override manufacturer/product but keep other fields
            set_field(message, "manufacturer", GARMIN_MANUFACTURER_ID)
            set_field(message, "product", GARMIN_PRODUCT_ID)
        builder.add(message)
    builder.build().to_file(str(new_file_path))
    msg = f"Cleaned-up file saved as < {SCRIPT_DIR}/{new_file_path.name} >."
    logger.info(msg)


def get_fit_files(fitfile_location: Path) -> list:
    """Returns a list of all .fit files based in the fitfile location.

    Args:
        fitfile_location (Path): location with .fit files to be processed

    Returns:
        list: list of all .fit files based in the fitfile location

    """
    return list(fitfile_location.glob("*.fit"))


def get_most_recent_fit_file(fitfile_location: Path) -> Path | None:
    """Returns the most recent .fit file based on versioning in the filename.

    Args:
        fitfile_location (Path): The directory containing the .fit files.

    Returns:
        Path: The path to the most recent .fit file

    """
    fit_files = list(fitfile_location.glob("*.fit"))
    if fit_files:
        fit_files = sorted(
            fit_files,
            key=lambda f: tuple(map(int, re.findall(r"(\d+)", f.stem.split("-")[-1]))),
            reverse=True,
        )
        return fit_files[0] if fit_files else Path()
    return None


def get_fit_files_in_directory(fitfile_location: Path) -> list | None:
    """Returns all .fit files in a directory.

    Args:
        fitfile_location (Path): The directory containing the .fit files.

    Returns:
        list: a list with the paths to .fit files

    """
    fit_files = list(fitfile_location.glob("*.fit"))
    if fit_files:
        fit_files = sorted(
            fit_files,
            key=lambda f: tuple(map(int, re.findall(r"(\d+)", f.stem.split("-")[-1]))),
            reverse=True,
        )
        return fit_files or [Path()]
    return None


def generate_new_filename(fit_file: Path) -> str:
    """Generates a new filename with a timestamp."""
    timestamp = datetime.now(tz=get_localzone()).strftime("%Y-%m-%d_%H%M%S")
    return f"{fit_file.stem}_{timestamp}.fit"


def process_fit_files(client: Garmin, fitfile_location: Path, backup_location: Path) -> list[Path]:
    """Clean up and upload a .fit file or all .fit files in a directory.

    A failing file does not stop the remaining files from being processed.

    Args:
        client (Garmin): The authenticated Garmin Connect client.
        fitfile_location (Path): The .fit file or the directory containing the .fit files.
        backup_location (Path): The directory for backup of .fit files.

    Returns:
        list: list of paths to the original .fit files that could not be processed or uploaded.

    """
    if fitfile_location.is_dir():
        msg = f"Checking for .fit files in directory: < {fitfile_location} >."
        logger.debug(msg)
        fit_files = get_fit_files_in_directory(fitfile_location)
        if not fit_files:
            logger.info("No .fit files found.")
            return []
    elif fitfile_location.is_file():
        fit_files = [fitfile_location]
    else:
        logger.info("Not a .fit file.")
        return []
    return [fit_file for fit_file in fit_files if not process_fit_file(client, fit_file, backup_location)]


def process_fit_file(client: Garmin, fit_file: Path, backup_location: Path) -> bool:
    """Clean up a .fit file, upload it and move the original to the "uploaded" directory.

    The original file is only moved once Garmin Connect has the activity.
    Otherwise it stays in place for the next run and the cleaned copy is removed.

    Args:
        client (Garmin): The authenticated Garmin Connect client.
        fit_file (Path): The path to the original .fit file.
        backup_location (Path): The directory for backup of .fit files.

    Returns:
        bool: True if Garmin Connect has the activity, False otherwise.

    """
    new_file_path = cleanup_and_save_fit_file(fit_file, backup_location)
    if new_file_path is None:
        return False
    try:
        upload_fit_file_to_garmin(client, new_file_path)
    except Exception as e:
        msg = f"Failed to upload < {fit_file.name} >, keeping the file: {e}"
        logger.exception(msg)
        new_file_path.unlink(missing_ok=True)
        return False
    uploaded_path = backup_location / "uploaded"
    uploaded_path.mkdir(exist_ok=True)
    fit_file.rename(uploaded_path / fit_file.name)
    return True


def cleanup_and_save_fit_file(fitfile_location: Path, backup_location: Path) -> Path | None:
    """Clean up a .fit file and save it with a timestamped filename.

    Args:
        fitfile_location (Path): The path to the original .fit file.
        backup_location (Path): The directory for backup of .fit files.

    Returns:
        Path: The path to the newly saved and cleaned .fit file,
        or None if the file could not be processed.

    """
    msg = f"Processing .fit file: < {fitfile_location.name} >."
    logger.debug(msg)
    new_filename = generate_new_filename(fitfile_location)

    if not backup_location.exists():
        msg = f"The backup directory < {backup_location} > does not exist. Did you delete it?"
        logger.error(msg)
        return None

    new_file_path = backup_location / new_filename
    msg = f"Cleaning up {fitfile_location.name}."
    logger.info(msg)

    try:
        cleanup_fit_file(fitfile_location, new_file_path)
    except Exception as e:
        msg = f"Failed to process < {fitfile_location.name} >: {e}."
        logger.exception(msg)
        return None
    msg = f"Successfully cleaned < {fitfile_location.name} > and saved it as < {new_file_path.name} >."
    logger.info(msg)
    return new_file_path


def get_failure_messages(answer: object) -> list[dict]:
    """Return the failure messages of Garmin's import answer.

    Args:
        answer (object): The decoded JSON answer of the upload request.

    Returns:
        list: the messages of all failures, empty if there are none.

    """
    detail = answer.get("detailedImportResult") if isinstance(answer, dict) else None
    failures = (detail.get("failures") if isinstance(detail, dict) else None) or []
    return [message for failure in failures for message in failure.get("messages") or [{}]]


def is_duplicate(messages: list[dict]) -> bool:
    """Check if all failure messages report an activity that already exists."""
    return bool(messages) and all(
        message.get("code") == DUPLICATE_MESSAGE_CODE or "duplicate" in str(message.get("content")).lower()
        for message in messages
    )


def send_fit_file(client: Garmin, file_path: Path) -> object:
    """Send a .fit file to Garmin Connect and return the decoded answer."""
    return client.upload_activity(str(file_path))


def upload_fit_file_to_garmin(client: Garmin, file_path: Path) -> None:
    """Upload a .fit file to Garmin and evaluate the answer.

    Returns normally only if Garmin Connect accepted the file or already has the activity.

    Args:
        client (Garmin): The authenticated Garmin Connect client.
        file_path (Path): The path to the .fit file to upload.

    Returns:
        None

    Raises:
        UploadError: If Garmin Connect rejected the file for any reason but a duplicate.

    """
    try:
        answer = send_fit_file(client, file_path)
    except GarminConnectConnectionError as e:
        response = e.response
        status = response.status_code if response is not None else None
        try:
            messages = get_failure_messages(response.json()) if response is not None else []
        except ValueError:
            messages = []
        # a conflict without readable details is a duplicate, too
        if status == HTTP_CONFLICT and (not messages or is_duplicate(messages)):
            logger.info("Duplicate activity found on Garmin Connect.")
            return
        msg = f"Garmin Connect answered with HTTP status {status}: {messages or e}"
        raise UploadError(msg) from e

    logger.debug(answer)
    # Garmin also reports failures in answers with a successful HTTP status
    messages = get_failure_messages(answer)
    if is_duplicate(messages):
        logger.info("Duplicate activity found on Garmin Connect.")
    elif messages:
        msg = f"Garmin Connect rejected the file: {messages}"
        raise UploadError(msg)
    else:
        msg = f"Successfully uploaded < {file_path.name} >."
        logger.info(msg)


def parse_arguments() -> dict:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Upload my whoosh fit file(s) from given directory to Garmin")
    parser.add_argument(
        "--fit-file-location",
        metavar="PATH",
        required=False,
        help="the path to the fit file directory (required unless --login-only is given)",
    )
    parser.add_argument(
        "--backup-location",
        metavar="PATH",
        required=False,
        help="the path to the backup directory (required unless --login-only is given)",
    )
    parser.add_argument(
        "--garmin-username",
        metavar="USERNAME",
        required=False,
        help="the garmin username for upload (default: environment variable GARMIN_USERNAME)",
    )
    parser.add_argument(
        "--garmin-password",
        metavar="PASSWORD",
        required=False,
        help="the garmin password for upload (default: environment variable GARMIN_PASSWORD)",
    )
    parser.add_argument(
        "--token-store",
        metavar="PATH",
        required=False,
        help="the directory or .json file for the garmin tokens (default: .garminconnect next to the script)",
    )
    parser.add_argument(
        "--login-only",
        action="store_true",
        help="log in to garmin, save the tokens and exit without converting or uploading anything",
    )
    parser.add_argument(
        "--loglevel",
        default="DEBUG",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Set the logging level",
    )
    args = parser.parse_args()
    if not args.login_only:
        required = {"--fit-file-location": args.fit_file_location, "--backup-location": args.backup_location}
        missing = [name for name, value in required.items() if not value]
        if missing:
            parser.error(f"the following arguments are required: {', '.join(missing)}")
    return vars(args)


def main() -> None:
    """Main function to authenticate to Garmin, clean and save the FIT file and upload it to Garmin.

    Returns:
        None

    Exits:
        Exits with status 1 if a file could not be processed or uploaded.

    """

    # get command line arguments
    args = parse_arguments()
    # Convert the log level from string to the appropriate logging level
    numeric_level = getattr(logging, args["loglevel"].upper())
    # setup logging
    logger = setup_logging(level=numeric_level)
    logger.info("Starting MyWhoosh2Garmin...")

    # ensure packages
    ensure_packages()

    client = authenticate_to_garmin(args)
    if args["login_only"]:
        logger.info("Login only: nothing was converted or uploaded.")
        return

    msg = f"FIT file location: < {args['fit_file_location']} >."
    logger.info(msg)
    failed_files = process_fit_files(client, Path(args["fit_file_location"]), Path(args["backup_location"]))
    if failed_files:
        msg = f"Not uploaded: {', '.join(fit_file.name for fit_file in failed_files)}."
        logger.error(msg)
        sys.exit(1)


if __name__ == "__main__":
    main()
