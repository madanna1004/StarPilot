"""No direct Wi-Fi link (TDLS) between the phone and the comma (2026-12-24).

Both are guests of another phone's hotspot. The navigation phone then offers a link past the hotspot. When its set-up
fails on the comma's side, the phone goes on sending into it: twice on 12-24 the navigation stopped 7-11 s later and
stayed away for the rest of the drive. Refused, everything keeps going through the hotspot, as it does anyway until the
link is up. wpa_supplicant holds the setting in memory only, so it is set again whenever the phone connects.
"""
import subprocess

COMMAND = ("wpa_cli", "-i", "wlan0", "set", "tdls_disabled", "1")


def refuse(run=subprocess.run) -> bool:
  try:
    return run(COMMAND, capture_output=True, text=True, timeout=3).stdout.strip() == "OK"
  except (OSError, subprocess.SubprocessError):
    return False
