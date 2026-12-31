"""The signed release `.apk`, run by scripts\\build-apk.cmd on the build machine.

The release key stays here: a PKCS12 keystore in %LOCALAPPDATA%\\Clark\\android\\release.p12 and its password in
keyring clark.core/android.release_key, both made on the first run. Lose them and the installed app cannot be
updated (Android refuses another key): back up the keystore and the password together, apart from the phone.
The password reaches keytool and Gradle only through the environment, never a command line or a file.
The key's subject is DNAME, Clark's publisher; the Windows `.exe`s are signed with the same subject
(clients/ui/desktop/build.gradle.kts `signer`). A keystore with another subject is moved aside (kept, same password)
and a new key made: the installed app must then be removed once before the new `.apk` installs.
The phone's app, or with --watch the watch's: the same id and key, another build (the `phone` and `wear` flavors).
The result is Clark-Phone-<version>.apk or Clark-Watch-<version>.apk at the top of the repository.
With --install, the `.apk` is installed over adb on the one connected device; with several, on the one --serial names.
A watch also gets everything adb can allow (`watch_setup`); the exit code is 1 when some of it is missing."""

import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import keyring

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "clients" / "android"
STORE = Path(os.environ["LOCALAPPDATA"]) / "Clark" / "android" / "release.p12"
ENTRY = "android.release_key"
DNAME = "CN=Clark, O=Aston4215, C=KR"
FORM = "wear" if "--watch" in sys.argv[1:] else "phone"
APK = ANDROID / "app" / "build" / "outputs" / "apk" / FORM / "release" / f"app-{FORM}-release.apk"
VERSION = re.search(r'versionName = "([^"]+)"', (ANDROID / "app" / "build.gradle.kts").read_text(encoding="utf-8"))[1]
OUT = ROOT / f"Clark-{'Watch' if FORM == 'wear' else 'Phone'}-{VERSION}.apk"
APP = "com.aston4215.clark"
GRANTS = (
    "RECORD_AUDIO",
    "POST_NOTIFICATIONS",
    "BLUETOOTH_CONNECT",
    "ACTIVITY_RECOGNITION",
    "ACCESS_FINE_LOCATION",
    "ACCESS_BACKGROUND_LOCATION",
    "health.READ_HEART_RATE",
    "health.READ_HEALTH_DATA_IN_BACKGROUND",
)


def jdk_tool(name: str) -> str:
    java_home = os.environ.get("JAVA_HOME", r"C:\Program Files\Android\Android Studio\jbr")
    return str(Path(java_home) / "bin" / f"{name}.exe")


def subject(password: str) -> str:
    """The keystore's `clark` key subject, as keytool prints it (`Owner: CN=..., O=...`)."""
    # keytool's labels follow the locale ("소유자:" on a Korean Windows): English, so "Owner:" is found.
    out = subprocess.run(
        [
            jdk_tool("keytool"),
            "-J-Duser.language=en",
            "-J-Duser.country=US",
            "-list",
            "-v",
            "-keystore",
            str(STORE),
            "-storetype",
            "pkcs12",
            "-alias",
            "clark",
            "-storepass:env",
            "CLARK_SIGNING_PASSWORD",
        ],
        env={**os.environ, "CLARK_SIGNING_PASSWORD": password},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found = re.search(r"^Owner: (.+)$", out, re.MULTILINE)
    if not found:  # never rotate a key whose subject could not be read
        sys.exit(f"Could not read the subject of {STORE} from keytool's output; the key was left as it is.")
    return found.group(1).strip()


def release_key() -> str:
    password = keyring.get_password("clark.core", ENTRY)
    if STORE.exists():
        if not password:
            sys.exit(f"{STORE} exists but keyring clark.core/{ENTRY} is empty: restore the password from the backup.")
        old = subject(password)
        if old == DNAME:
            return password
        aside = STORE.with_name(f"release-{datetime.now():%Y%m%d-%H%M%S}.p12")
        STORE.rename(aside)
        print(f"The release key's subject was {old!r}, not {DNAME!r}: kept it as {aside} (same password).")
    if password is None:
        password = secrets.token_urlsafe(32)
        keyring.set_password("clark.core", ENTRY, password)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            jdk_tool("keytool"),
            "-genkeypair",
            "-keystore",
            str(STORE),
            "-storetype",
            "pkcs12",
            "-alias",
            "clark",
            "-keyalg",
            "RSA",
            "-keysize",
            "3072",
            "-validity",
            "10000",
            "-dname",
            DNAME,
            "-storepass:env",
            "CLARK_SIGNING_PASSWORD",
        ],
        env={**os.environ, "CLARK_SIGNING_PASSWORD": password},
        check=True,
    )
    print(f"Made the release key: {STORE} (password in keyring clark.core/{ENTRY}). Back up both together.")
    return password


def target(listed: str, args: list[str]) -> str:
    """The serial to install on, from `adb devices`: never a guess between several, one that is offline included."""
    serials = [line.split("\t")[0] for line in listed.splitlines() if "\t" in line]
    named = args[args.index("--serial") + 1 :][:1] if "--serial" in args else serials
    if len(named) == 1 and named[0] in serials:
        return named[0]
    sys.exit(f"Name the device to install on with --serial <serial>. Connected: {', '.join(serials) or 'none'}.")


def components(listed: str) -> set[str]:
    """A setting's `package/class:package/class` with every class in full: Android may write a short one back long."""
    split = [name.partition("/") for name in listed.split(":") if name not in ("", "null")]
    return {f"{app}/{app if cls.startswith('.') else ''}{cls}" for app, _, cls in split}


def watch_setup(adb: list[str]) -> list[str]:
    """What the owner would otherwise tap through on the watch, read back at the end: the names of what is still
    missing."""

    def sh(*args: str) -> str | None:
        """The output; None when the command failed. Quoted: the watch's shell parses the line again (`$` in a
        class)."""
        # the watch's text, not the Windows code page
        done = subprocess.run(
            [*adb, "shell", *map(shlex.quote, args)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return done.stdout.strip() if done.returncode == 0 else None

    def setting(table: str, name: str) -> str:
        return sh("settings", "get", table, name) or ""

    listener, control = f"{APP}/{APP}.notify.PhoneNotifications", f"{APP}/{APP}.control.ControlService"
    knock = f"{APP}/{APP}.TalkActivity"
    for name in GRANTS:
        sh("pm", "grant", APP, f"android.permission.{name}")
    sh("appops", "set", APP, "SYSTEM_ALERT_WINDOW", "allow")
    sh("dumpsys", "deviceidle", "whitelist", f"+{APP}")
    sh("cmd", "notification", "allow_listener", listener)
    sh("cmd", "notification", "allow_dnd", APP)
    sh("cmd", "role", "add-role-holder", "android.app.role.ASSISTANT", APP)
    old = sh("settings", "get", "secure", "enabled_accessibility_services")
    if old is not None:  # unread, a write would switch off the owner's other services
        if control not in components(old):
            both = control if old in ("", "null") else f"{old}:{control}"
            sh("settings", "put", "secure", "enabled_accessibility_services", both)
        sh("settings", "put", "secure", "accessibility_enabled", "1")
    sh("settings", "put", "global", "setting_gesture_launch_app", knock)

    time.sleep(2)  # Android writes the two notification settings a moment later
    granted = sh("dumpsys", "package", APP) or ""
    services = components(setting("secure", "enabled_accessibility_services"))
    done = {name: f"android.permission.{name}: granted=true" in granted for name in GRANTS} | {
        "display over other apps": "SYSTEM_ALERT_WINDOW: allow"
        in (sh("appops", "get", APP, "SYSTEM_ALERT_WINDOW") or ""),
        "battery exemption": f",{APP}," in (sh("dumpsys", "deviceidle", "whitelist") or ""),
        "notification access": listener in components(setting("secure", "enabled_notification_listeners")),
        "Do Not Disturb access": APP in setting("secure", "enabled_notification_policy_access_packages").split(":"),
        "Clark as the assistant": APP
        in (sh("cmd", "role", "get-role-holders", "android.app.role.ASSISTANT") or "").split(),
        "accessibility service": old is not None
        and components(old) | {control} <= services
        and setting("secure", "accessibility_enabled") == "1",
        "Knock knock": setting("global", "setting_gesture_launch_app") == knock,
    }
    missing = [name for name, ok in done.items() if not ok]
    if missing:
        print(f"Not set up on the watch: {', '.join(missing)}. Run this again, or allow them in the watch's settings.")
    else:
        print("Set up the watch. If Knock knock is off: Settings > Buttons and gestures > Knock knock.")
    return missing


def main() -> int:
    install = "--install" in sys.argv[1:]
    if install:  # before the build: a missing or unnamed device stops at once
        adb = shutil.which("adb") or str(
            Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
        )
        listed = subprocess.run(
            [adb, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True
        ).stdout
        device = [adb, "-s", target(listed, sys.argv[1:])]
    password = release_key()
    count = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    env = {**os.environ, "CLARK_SIGNING_STORE": str(STORE), "CLARK_SIGNING_PASSWORD": password}
    gradle = subprocess.run(
        [str(ANDROID / "gradlew.bat"), f":app:assemble{FORM.capitalize()}Release", f"-Pclark.versionCode={count}"],
        cwd=ANDROID,
        env=env,
        check=False,
    )
    if gradle.returncode != 0:
        print("The build failed: see the error above.")
        return 1
    shutil.copyfile(APK, OUT)
    print(f"Built {OUT} (versionCode {count}).")
    if not install:
        return 0
    if subprocess.run([*device, "install", "-r", str(OUT)], check=False).returncode != 0:
        print("The install failed. A debug build signed with another key must be removed first (Settings > Apps >")
        print("Clark > Uninstall), then run this again; check also that the device is connected and allows debugging.")
        return 1
    missing = watch_setup(device) if FORM == "wear" else []
    screen = ".TalkActivity" if FORM == "wear" else ".ui.UiActivity"
    subprocess.run([*device, "shell", "am", "start", "-n", f"{APP}/{screen}"], check=False)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
