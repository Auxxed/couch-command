# Couch Command

**A zero-dependency local web app that turns any phone into a remote for your Linux PC, game library, touchpad/keyboard, and living-room TV.**

Website: **https://auxxed.github.io/couch-command/**

Built with Python's standard library alone (`couchd.py`) and served as an installable home-screen PWA on your local network. Works on **any Linux desktop or HTPC** (Arch, Ubuntu, Fedora, SteamOS, Bazzite) — optional integrations (LG/Google TV/Roku remotes, Sunshine/Moonlight streaming, OpenRGB desk lights, QuickPuff, and AI remote agents) automatically activate when installed and stay hidden when absent.

---

## Use Cases

- **Wireless PC Touchpad & Keyboard (`/dev/uinput`)** — Dismiss game launchers, log in, scroll a browser, or type text from the couch using a real virtual mouse and keyboard (drag, tap-to-click, tap-and-hold drag, two-finger scroll/right-click, Esc/Tab/Super/Backspace/Enter).
- **Couch Game Launcher** — Browse **Steam**, non-Steam shortcuts, **Lutris**, and emulated games sorted newest-played first, with source filters. Launch on your desk, living-room TV, or a Sunshine/Moonlight stream.
- **Game Night Streaming & Multi-Room Handoff** — Stream Steam or Desktop from Sunshine to Moonlight on a living-room or bedroom streaming box (or toggle a direct HDMI TV display), with one-tap **End & TV off**.
- **Living-Room & Bedroom TV Remote** — Power, hold-to-repeat volume, HDMI inputs, d-pad, Now Playing media controls, TV picture/sound/sleep-timer sliders, and opening shared YouTube links straight into SmartTube.
- **One-Tap Goodnight Routine** — Turn off checked devices in parallel: living-room TV (ending Game Night and returning audio to desk), bedroom TV, QuickPuff (stops heating + lantern off), desk lights, and optional PC suspend (with Wake-on-LAN support).
- **Remote AI Coding Agents** — Toggle Claude Code Remote Control and Gemini/Antigravity Remote Control from your phone and check active usage meters without walking back to your desk.
- **Safe QuickPuff Card** — When [QuickPuff](https://auxxed.github.io/quickpuff/) is running locally, monitor chamber temperature, switch profiles, adjust lights, or stop heating from your phone (by design, the phone can never start heating).

---

## Quick Start (Any Linux Desktop / HTPC)

Requires **Python 3.10+** (standard library only — zero pip dependencies).

```bash
git clone https://github.com/Auxxed/couch-command.git
cd couch-command
./install.sh
```

`install.sh` installs `~/.local/bin/couch-command`, enables the `couch-command` systemd user service on port `8787`, prints your 4-digit sign-in PIN, and runs `couchd.py doctor` to show which optional integrations were detected.

Open `http://<your-pc-ip>:8787` on your phone and tap **Add to Home Screen**.

### Manual / Custom Run

```bash
python3 -I couchd.py serve --port 8787                # dual-stack :: / 0.0.0.0
python3 -I couchd.py serve --host 192.168.1.50 --port 8787
python3 -I couchd.py doctor                           # check permissions & integrations
python3 -I couchd.py pin                              # show current 4-digit PIN(s)
python3 -I couchd.py pin --new                        # rotate PIN and sign out all phones
python3 -I couchd.py pin --add 1234                   # add an extra PIN (--remove to drop)
python3 -I couchd.py devices                          # list signed-in phones (--revoke ID|all)
```

Allow your home LAN subnet through your firewall:

```bash
sudo ufw allow from 192.168.0.0/16 to any port 8787 proto tcp
# or on Fedora / firewalld:
sudo firewall-cmd --add-port=8787/tcp --permanent && sudo firewall-cmd --reload
```

For the **PC Touchpad & Keyboard** tab on standard Linux distros, ensure your user can write to `/dev/uinput` (e.g., `sudo usermod -aG input "$USER"` plus a udev rule `KERNEL=="uinput", GROUP="input", MODE="0660"`).

---

## Configuration & Environment Overrides

State and config live in `$XDG_STATE_HOME/couch-command/config.json` (mode `0600`):

- `pc_input`, `streamer_input`, `ps5_input` — HDMI input IDs (`HDMI_1`, `HDMI_2`, etc.; PS5 is auto-detected over HDMI-CEC when named).
- `game_night` — `"stream"` (Sunshine → Moonlight) or `"hdmi"` (direct cable).
- `roku_host`, `bedroom_input` — Optional bedroom Roku TV + Google TV box (auto-discovered by SSDP serial if IP changes).
- `claude_dir`, `claude_mode`, `gemini_name` — Settings for the optional Agents tab.

Optional environment variables for non-default hardware paths:

- `COUCH_TV_DESC` — Hyprland monitor description prefix for HDMI TV mode.
- `COUCH_AUDIO_CARD` — PipeWire/PulseAudio ALSA card name for TV/desk audio switching.
- `COUCH_STEAM_DIR` / `COUCH_LUTRIS_DIR` — Override Steam or Lutris data directories.
- `QUICKPUFF_SOCKET` — Override QuickPuff Unix socket path.

---

## Optional Integrations

- **TV & Streaming Box (`auxxed.tvremote`)** — Routes LG webOS + Google TV Streamer commands through `omarchy-shell tv ...` so each device holds a single persistent connection; bedroom Google TV box uses an isolated state directory (`$XDG_STATE_HOME/couch-command/bedroom/`).
- **QuickPuff (`$XDG_RUNTIME_DIR/quickpuff.sock`)** — Verified via `SO_PEERCRED`; supports status, profile selection (locked while heating), `stop_heat`, and full LED/light controls. No heat-start route exists.
- **Desk Lights** — Calls `omarchy-shell lights off` in the Goodnight routine when available.
- **Wake-on-LAN** — Enable WoL on your NIC (`nmcli connection modify "<conn>" 802-3-ethernet.wake-on-lan magic`) to wake a sleeping PC from any phone WoL app on home Wi-Fi.
- **Self-Testing Auto-Updater (`couch-update`)** — `python3 couch-update install` checks GitHub every 2 minutes, runs tests in a throwaway copy, waits until no scene is active, and rolls back automatically if health checks fail.

---

## Security Model

- Accepts connections only from private/loopback networks.
- 4-digit PIN auth with brute-force lockout (5 attempts per phone, 20 total per 10 minutes).
- `HttpOnly`, `SameSite=Strict` session cookies stored only as SHA-256 hashes in `0600` config.
- Every `POST` requires `X-Couch: 1`; all actions map to fixed allowlisted commands with zero shell injection surface.
- Treat your PIN with the same trust as handing someone your keyboard (the PC tab controls mouse & keyboard input).

---

## Tests & Verification

```bash
python3 -I tests/test_couchd.py
python3 -I tests/test_update.py
python3 -I tests/test_bedroom_stream.py
python3 -I tests/property_check.py
```
