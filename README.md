<h1 id="title">myWhoosh2Garmin</h1>

<h2>🧐Features</h2>

*   Processes all .fit files of a directory, for example the one of your MyWhoosh installation.
*   Fix the missing power & heart rate averages.
*   Removes the temperature.
*   Keeps the original and the fixed .fit file in a backup folder.
*   Uploads the fixed .fit file to Garmin Connect.

<h2>🛠️ Installation Steps:</h2>

Requires Python 3.12 or later.

<p>1. Download `myWhoosh2Garmin.py` and `Pipfile` to a folder of your choosing.</p>

<p>2. Go to the folder where you downloaded the script in a shell.</p>

- <b>macOS:</b> Terminal of your choice. 
- <b>Windows:</b> Start > Run > cmd or Start > Run > powershell

<p>3. Install `pipenv` (if not already installed):</p>

```
pip3 install pipenv
or
pip install pipenv
```
<p>4. Install dependencies in a virtual environment:</p>

```
pipenv install
```

<p>5. Activate the virtual environment:</p>

```
pipenv shell
```

<p>6. Create a backup folder and run the script with the folder of your .fit files:</p>

```
mkdir backup
python3 myWhoosh2Garmin.py --fit-file-location <FOLDER_WITH_FIT_FILES> --backup-location backup
```

On Windows, use `python` instead of `python3`. Put paths with spaces in quotes. MyWhoosh saves the .fit files here:

- <b>macOS:</b> `~/Library/Containers/com.whoosh.whooshgame/Data/Library/Application Support/Epic/MyWhoosh/Content/Data`
- <b>Windows:</b> `%LOCALAPPDATA%\Packages\MyWhooshTechnologyService.<ID>\LocalCache\Local\MyWhoosh\Content\Data`

<p>7. Enter your Garmin Connect credentials (and the MFA code, if you use two-factor authentication)</p>

```
2024-11-21 10:08:04,014 No existing session. Please log in.
Username: <YOUR_EMAIL>
Password:
2024-11-21 10:08:33,545 Authenticating...

2024-11-21 10:08:37,107 Successfully authenticated!
```

The tokens are saved in `.garminconnect` next to the script and renewed automatically, so the password is only needed again if Garmin rejects them. Treat this directory like a password. Tokens from older versions (`.garth`) cannot be converted.

To log in and save the tokens without converting or uploading anything:

```
python3 myWhoosh2Garmin.py --login-only
```

Without a terminal, set the environment variables `GARMIN_USERNAME` and `GARMIN_PASSWORD`. Other users of the computer can see a password given with `--garmin-password` in the process list.

Use `--token-store PATH` to save the tokens somewhere else.

<p>8. Run the script again when you're done riding or running.</p>

The fixed file is saved in the backup folder with the current time in its name. Once Garmin Connect has the activity, the original file is moved to the folder `uploaded` in the backup folder. If the upload fails, the original stays where it is and the next run tries again.

<p>(9. Or see below to automate the process)</p>

<h2>ℹ️ Automation tips</h2> 

What if you want to automate the whole process:
<h3>macOS</h3>

PowerShell on macOS (Verified & works)

You need Powershell

```shell
brew install powershell/tap/powershell
```

```powershell
# Define the JSON config file path
$configFile = "$PSScriptRoot\mywhoosh_config.json"
$myWhooshApp = "myWhoosh Indoor Cycling App.app"

# Check if the JSON file exists and read the stored path
if (Test-Path $configFile) {
    $config = Get-Content -Path $configFile | ConvertFrom-Json
    $mywhooshPath = $config.path
} else {
    $mywhooshPath = $null
}

# Validate the stored path
if (-not $mywhooshPath -or -not (Test-Path $mywhooshPath)) {
    Write-Host "Searching for $myWhooshApp"
    $mywhooshPath = Get-ChildItem -Path "/Applications" -Filter $myWhooshApp -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1

    if (-not $mywhooshPath) {
        Write-Host " not found!"
        exit 1
    }

    $mywhooshPath = $mywhooshPath.FullName

    # Store the path in the JSON file
    $config = @{ path = $mywhooshPath }
    $config | ConvertTo-Json | Set-Content -Path $configFile
}

Write-Host "Found $myWhooshApp at $mywhooshPath"

Start-Process -FilePath $mywhooshPath

# Wait for the application to finish
Write-Host "Waiting for $myWhooshApp to finish..."
while ($process = ps -ax | grep -i $myWhooshApp | grep -v "grep") {
    Write-Output $process
    Start-Sleep -Seconds 5
}

# Run the Python script
Write-Host "$myWhooshApp has finished, running Python script..."
python3 "<PATH_WHERE_YOUR_SCRIPT_IS_LOCATED>/MyWhoosh2Garmin/myWhoosh2Garmin.py" --fit-file-location "<FOLDER_WITH_FIT_FILES>" --backup-location "<YOUR_BACKUP_FOLDER>"
```

AppleScript (need to test further)

```applescript
TODO: needs more work
```

<h3>Windows</h3>

Windows .ps1 (PowerShell) file (Untested on Windows)
```powershell
# Define the JSON config file path
$configFile = "$PSScriptRoot\mywhoosh_config.json"

# Check if the JSON file exists and read the stored path
if (Test-Path $configFile) {
    $config = Get-Content -Path $configFile | ConvertFrom-Json
    $mywhooshPath = $config.path
} else {
    $mywhooshPath = $null
}

# Validate the stored path
if (-not $mywhooshPath -or -not (Test-Path $mywhooshPath)) {
    Write-Host "Searching for mywhoosh.exe..."
    $mywhooshPath = Get-ChildItem -Path "C:\PROGRAM FILES" -Filter "mywhoosh.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1

    if (-not $mywhooshPath) {
        Write-Host "mywhoosh.exe not found!"
        exit 1
    }

    $mywhooshPath = $mywhooshPath.FullName

    # Store the path in the JSON file
    $config = @{ path = $mywhooshPath }
    $config | ConvertTo-Json | Set-Content -Path $configFile
}

Write-Host "Found mywhoosh.exe at $mywhooshPath"

# Start mywhoosh.exe
Start-Process -FilePath $mywhooshPath

# Wait for the application to finish
Write-Host "Waiting for mywhoosh to finish..."
while (Get-Process -Name "mywhoosh" -ErrorAction SilentlyContinue) {
    Start-Sleep -Seconds 5
}

# Run the Python script
Write-Host "mywhoosh has finished, running Python script..."
python "C:\Path\to\myWhoosh2Garmin.py" --fit-file-location "<FOLDER_WITH_FIT_FILES>" --backup-location "<YOUR_BACKUP_FOLDER>"
```

<h2>💻 Built with</h2>

Technologies used in the project:

* Neovim
*   <a href="https://github.com/cyberjunky/python-garminconnect">garminconnect</a>
*   <a href="https://bitbucket.org/stagescycling/fit_tool/src/main/">Fit\_tool</a>
