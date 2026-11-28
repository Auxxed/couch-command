#!/usr/bin/env python3
"""Couch Command: a phone remote for the living room. Standard library only.

  couchd.py serve [--port N]   run the web server (default port 8787)
  couchd.py pin                show the PINs that sign in
  couchd.py pin --new          new PIN; drops extra PINs, signs every phone out
  couchd.py pin --add NNNN     also accept NNNN
  couchd.py pin --remove NNNN  stop accepting an extra PIN

TV and Streamer control go through the auxxed.tvremote bar plugin
(`omarchy-shell tv ...`), so there is one connection to each device.
The TV as a PC display reuses the flag that ~/.config/hypr/monitors.lua reads.
The Puffco Peak card asks the QuickPuff daemon's socket for its status and can
pick a profile or stop a heat cycle, nothing else: the phone never heats it.

State lives in $XDG_STATE_HOME/couch-command/config.json.
"""

import hashlib
import hmac
import http.client
import http.server
import ipaddress
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
HOME = os.path.expanduser("~")
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"), "couch-command")
CONFIG = os.path.join(STATE_DIR, "config.json")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
TV_FLAG = os.path.join(RUNTIME, "tv-display-enabled")
THEME = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"),
                     "omarchy/current/theme/colors.toml")
TV_BRIDGE = os.path.join(HOME, ".config/omarchy/plugins/auxxed.tvremote/bridge/tv.py")
STEAM = os.path.join(HOME, ".local/share/Steam")
LUTRIS = os.path.join(HOME, ".local/share/lutris")

# Matched by description, not port: the TV's connector name has changed before
# (HDMI-A-1 -> HDMI-A-2). Hyprland accepts "desc:" wherever it takes a monitor.
TV_DESC = "LG Electronics LG TV SSCR2"
TV_OUTPUT = f"desc:{TV_DESC}"
AUDIO_CARD = "alsa_card.pci-0000_01_00.1"
AUDIO = {
    "tv": ("output:hdmi-stereo", "alsa_output.pci-0000_01_00.1.hdmi-stereo"),
    "desk": ("output:hdmi-stereo-extra2", "alsa_output.pci-0000_01_00.1.hdmi-stereo-extra2"),
}
DEFAULTS = {"pc_input": "HDMI_2", "streamer_input": "HDMI_1", "ps5_input": "HDMI_3",
            "roku_host": "10.0.0.108", "bedroom_input": ""}
KEYS = {"up", "down", "left", "right", "ok", "back", "home", "settings", "playpause", "next", "previous"}
NOT_GAMES = re.compile(r"^(Proton|Steam Linux Runtime|Steamworks Common|SteamVR)|Redistributable", re.I)
COOKIE = "cc_token"
TOKEN_AGE = 365 * 24 * 3600
