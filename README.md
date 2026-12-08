# Couch Command

A phone on your home Wi-Fi can drive a Linux PC and the living-room TV. Couch Command is one Python file (`couchd.py`, standard library only) that serves a small web app. Open it in the phone browser and add it to the home screen.

Website: https://auxxed.github.io/couch-command/

<p>
  <img src="docs/screenshots/phone-tv.png" alt="Phone on the Remote tab, the TV remote: living room, volume, d-pad, and streamer apps" width="280">
  <img src="docs/screenshots/phone-pc.png" alt="Phone on the PC tab: shortcut keys and a touchpad" width="280">
</p>

The Remote tab (the TV remote) and the PC tab. These two were taken on a machine without a TV plugged in and without Hyprland, so the TV reads as off and the live desktop view stays hidden. On a set-up PC the same screens show the TV's apps and the monitor.

## What you can do

- **Remote tab.** Power, volume you can hold to repeat, HDMI inputs, a d-pad, Now Playing, picture and sound controls, and opening a YouTube link in SmartTube. Living room, and a bedroom TV when that is set up.
- **PC tab.** Touchpad and keyboard for the PC, through `/dev/uinput`. With `grim` on Hyprland it also streams the monitor you pick onto the phone.
- **Games.** Steam, non-Steam shortcuts, Lutris, and emulators, newest played first. Launch on the desk, the TV, or a Sunshine/Moonlight stream.
- **Game Night.** Stream Steam or the desktop from Sunshine to Moonlight, or use a direct HDMI cable. One tap ends the night and turns the TV off.
- **Goodnight.** Turn off the devices you check: living-room TV, bedroom TV, QuickPuff, desk lights, and optionally suspend the PC. Wake-on-LAN can wake it later.
- **Agents.** Start or stop Claude Code Remote Control and Gemini/Antigravity Remote Control, and check usage, when those tools are installed.
- **QuickPuff.** If [QuickPuff](https://auxxed.github.io/quickpuff/) is running, the phone can see chamber temperature, switch profiles, change lights, or stop heating. It cannot start heating.

Anything you do not have installed (an LG, Google TV, or Roku remote, Sunshine, OpenRGB, QuickPuff, the agent CLIs) stays out of the way. It runs on a normal Linux desktop or HTPC: Arch, Ubuntu, Fedora, SteamOS, Bazzite.

## Quick start

Python 3.10 or newer. No pip packages.

```bash
git clone https://github.com/Auxxed/couch-command.git
cd couch-command
./install.sh
```

`install.sh` puts `couch-command` on `~/.local/bin`, enables the `couch-command` systemd user service on port 8787, prints a 4-digit PIN, and runs `couchd.py doctor` so you can see what it found.

On the phone, open `http://<your-pc-ip>:8787` and tap Add to Home Screen.

### Run it by hand

```bash
python3 -I couchd.py serve --port 8787
python3 -I couchd.py serve --host 192.168.1.50 --port 8787
python3 -I couchd.py doctor
python3 -I couchd.py pin
python3 -I couchd.py pin --new
python3 -I couchd.py pin --add 1234
python3 -I couchd.py devices
```

`serve` listens on `::` and `0.0.0.0` unless you pass `--host`. `pin` prints the current PIN. `pin --new` makes a new one and signs every phone out. `pin --add` accepts an extra PIN, and `pin --remove` drops one. `devices` lists signed-in phones. `devices --revoke ID` or `devices --revoke all` signs them out.

If a firewall is up, let your home LAN through:

```bash
sudo ufw allow from 192.168.0.0/16 to any port 8787 proto tcp
```

On Fedora:

```bash
sudo firewall-cmd --add-port=8787/tcp --permanent && sudo firewall-cmd --reload
```

The PC tab needs write access to `/dev/uinput`. One way is `sudo usermod -aG input "$USER"` plus a udev rule `KERNEL=="uinput", GROUP="input", MODE="0660"`. Log out and back in after joining the group.

## PC tab

A live screen, a touchpad, and a keyboard:

- **Live screen.** While the PC tab is open, the selected Hyprland monitor streams over one WebSocket (`/api/pc/ws`, via `grim -c`, cursor included) onto a canvas. It pauses when you leave the tab, lock the phone, or turn the screen off. Switching monitors or toggling HD stays on the same connection. Tap to click, long-press or two-finger tap to right-click, two-finger drag to scroll, pinch to zoom and pan. Rotate to landscape or go fullscreen. Fullscreen has a floating bar that hides itself, a Touch / Pad switch, and a keyboard you can slide up.
- **Touchpad.** Drag to move, tap to click, tap then touch again and hold to drag. Two fingers scroll, or tap for a right-click. The Left and Right buttons press and release like real ones.
- **Keyboard.** Esc, Tab, Super, Backspace, and Enter, plus a row with sticky Ctrl and Alt, Del, and arrow keys. A text box types on the PC (US layout). Characters it cannot type are skipped and counted.
- While the TV is showing the PC (Game Night or the HDMI cable), opening the tab moves the pointer to the middle of that screen. Leaving the tab puts it back on the desk.
- The virtual mouse and keyboard is a `/dev/uinput` device named "Couch Command touchpad". It is created on first use and removed when `couchd` stops.

## Config

State lives in `$XDG_STATE_HOME/couch-command/config.json` (mode `0600`).

- `pc_input`, `streamer_input`, `ps5_input`: HDMI input ids such as `HDMI_1` or `HDMI_2`. The PS5 input is filled in over HDMI-CEC when the TV names it.
- `game_night`: `"stream"` (Sunshine to Moonlight) or `"hdmi"` (direct cable).
- `roku_host`, `bedroom_input`: optional bedroom Roku TV and Google TV box. The box is found again by SSDP serial if its IP changes.
- `claude_dir`, `claude_mode`, `gemini_name`: settings for the optional Agents tab.

Environment variables, if the defaults do not match the machine:

- `COUCH_TV_DESC`: Hyprland monitor description prefix for HDMI TV mode.
- `COUCH_AUDIO_CARD`: PipeWire or PulseAudio ALSA card name for TV and desk audio.
- `COUCH_STEAM_DIR` and `COUCH_LUTRIS_DIR`: Steam or Lutris data directories.
- `QUICKPUFF_SOCKET`: QuickPuff Unix socket path.

## Optional pieces

- **TV and streaming box (`auxxed.tvremote`).** LG webOS and Google TV Streamer commands go through `omarchy-shell tv`, so each device keeps one connection. The bedroom Google TV box uses its own state directory, `$XDG_STATE_HOME/couch-command/bedroom/`.
- **QuickPuff** (`$XDG_RUNTIME_DIR/quickpuff.sock`). Checked with `SO_PEERCRED`. Status, profile selection (locked while heating), `stop_heat`, and the light controls. There is no route that starts heating.
- **Desk lights.** The Goodnight routine calls `omarchy-shell lights off` when that command exists.
- **Wake-on-LAN.** Turn it on for the NIC (`nmcli connection modify "<conn>" 802-3-ethernet.wake-on-lan magic`) and a phone WoL app on the home Wi-Fi can wake a sleeping PC.
- **Updater (`couch-update`).** `python3 couch-update install` checks GitHub every 2 minutes, runs the tests in a throwaway copy, waits until nothing is in the middle of a scene, and rolls back if the health check fails.

## Security

- Connections are accepted only from private and loopback networks.
- 4-digit PIN, with a lockout after 5 wrong tries from one phone or 20 in total per 10 minutes.
- Session cookies are `HttpOnly` and `SameSite=Strict`. Only their SHA-256 hashes are stored, in a `0600` config file.
- Every `POST` needs the header `X-Couch: 1`. Actions map to a fixed list of commands. Nothing from the phone is passed to a shell.
- The PIN is as much trust as handing someone the keyboard. The PC tab moves the mouse and types.

## Tests

```bash
python3 -I tests/test_couchd.py
python3 -I tests/test_update.py
python3 -I tests/test_bedroom_stream.py
python3 -I tests/property_check.py
```

MIT licensed. See [LICENSE](LICENSE).
