# Couch Command

A phone remote for the living room and the bedroom, served from the PC on the home network.

- **Remote:** LG TV power, volume (with hold-to-repeat), inputs (Streamer, PC, Input sheet), d-pad,
  typing and opening links (including YouTube links straight into SmartTube, or sharing a link from
  your phone's Share menu). Now Playing card with media controls, Find remote, and a TV controls sheet
  (volume/backlight sliders, screen off, sleep timer, picture and sound modes).
  Everything goes through the `auxxed.tvremote` bar plugin (`omarchy-shell tv ...`),
  so the TV and Streamer each keep a single connection.
- **Games:** Steam games, Steam shortcuts (non-Steam games), Lutris and Omakade's emulated games
  (Lichii, Ryujinx, PCSX2), newest played first, with source filters and refresh. Play any game on the living-room TV, in the bedroom, or at the desk.
- **Game Night:** streams Steam or Desktop from Sunshine to Moonlight on either the living-room
  Streamer or the bedroom onn 4K Pro (or uses the HDMI cable if configured), with seamless room
  handoff and an **End & TV off** option.
- **Peak:** a Puffco Peak card under the Streamer apps, when QuickPuff runs on the PC (see below).
- **PC tab:** a touchpad and keyboard for the PC (see below).
- **Agents tab:** turns Claude Code Remote Control and Gemini / Antigravity Remote Control on the
  PC on and off, so your phone can start sessions that run on the PC, plus usage meters (see below).
- **Goodnight:** the moon at the top opens a sheet that turns off, in one tap, whatever is ticked:
  the living-room TV (ending Game Night and sending the sound back to the desk), the bedroom TV
  (ending a bedroom stream), the Peak (stops heating, lantern off) and the desk lights
  (`omarchy-shell lights off`). Sleeping the PC is there too, off by default; a Wake-on-LAN app on
  the phone wakes it again (see Waking the PC). Each part runs on its own, so a TV that doesn't answer doesn't stop the rest; the
  sheet only shows the bedroom, Peak and lights when this PC has them. The ticks stay on the phone.
- **Bedroom:** the switch at the top of the Remote tab moves the whole remote (including Game Night
  streaming, Now Playing, and link opening) to the bedroom's onn. 4K box on the Hisense Roku TV.
  The phone remembers which room it was on.

## Bedroom

The onn is a Google TV box like the Streamer, driven with the TV Remote plugin's own bridge
scripts (`atv.py` for keys and state, `adb.py` for apps, typing and play/pause), pointed at
`$XDG_STATE_HOME/couch-command/bedroom/auxxed.tvremote/` so its pairing never mixes with the
Streamer's. The bar plugin doesn't know the onn. The connection opens when a phone shows the
bedroom and closes after 10 idle minutes, which leaves the box free for the Google TV phone app.

- **Power** wakes or sleeps the onn; over HDMI-CEC that turns the Roku TV on (onto the onn) or off.
- **D-pad, back, home, settings, typing, apps** go to the onn. Apps are its home-screen apps,
  minus launchers, launcher plugins and helpers (`HIDDEN_APPS`).
- **Volume** goes to the TV. In the Roku's **Limited** network mode (it reports power and input
  but refuses key presses with 403) the onn sends it over HDMI-CEC as <User Control Pressed>
  volume messages. That needs the onn's CEC volume control on (it was off; switched on 2026-11-16 with
  `adb shell cmd hdmi_control cec_setting set volume_control_enabled 1`), since the onn itself
  sends HDMI at full volume.
- **The onn/Roku input buttons** show only when the TV takes key presses over ECP (port 8060):
  on the TV, Settings > System > Advanced system settings > Control by mobile apps >
  Network access: **Default**. Then power and volume are pressed on the TV directly too.
  Without them, waking the onn (or Home on it) switches the TV to it over HDMI-CEC.
- The Roku is found by address (`roku_host` in config.json) and, if that goes quiet, by its serial
  over SSDP. The HDMI port the Roku names after the onn ("bedroom Onn 4k") is saved as `bedroom_input`.

Pairing again (a code shows on the bedroom TV; adb must already be allowed there):

```sh
XDG_STATE_HOME=~/.local/state/couch-command/bedroom \
  python3 -I ~/.config/omarchy/plugins/auxxed.tvremote/bridge/atv.py pair 10.0.0.187
```

## PC tab

A live screen view, touchpad and keyboard for using the PC from your phone.

- **Live screen:** streams the selected Hyprland monitor over a single WebSocket (`/api/pc/ws`,
  via `grim -c`, cursor included) onto a `<canvas>` while the PC tab is open, pausing immediately
  when you leave the tab, lock your phone, or toggle the screen off. Swapping monitors or toggling
  **HD** happens instantaneously on the same connection without reconnecting. Tap directly on the
  screen to click, long-press or two-finger tap to right-click, two-finger drag to scroll, pinch
  to zoom & pan, or rotate to landscape / expand to **fullscreen** (with an auto-hiding floating
  HUD, Touch / Pad mode switch, and slide-up keyboard dock).
- **Touchpad:** drag to move; tap to click; tap, then touch again and hold to drag. Two fingers
  scroll, or tap for a right-click. The Left and Right buttons under the pad press and release like
  real ones.
- **Keyboard:** Esc, Tab, Super, Backspace and Enter, plus an expandable row with sticky Ctrl/Alt
  modifiers, Del and arrow keys, and a box that types text on the PC (US layout; characters it can't
  type are skipped and counted).
- While the TV shows the PC (Game Night or the HDMI cable), opening the tab moves the pointer to
  the middle of that screen, and leaving the tab puts it back on the desk where it was.
- Uses a virtual mouse and keyboard made through `/dev/uinput` ("Couch Command touchpad"), which
  the desktop session can write to. It's made on first use and goes away when couchd stops.

## Agents tab

- **Claude on your phone** runs `claude remote-control --permission-mode <claude_mode>` in
  `claude_dir` (config; `~/Work` and `auto` by default, the mode `omarchy agent` starts Claude in)
  as the user unit `couch-claude-remote`, so the Claude app (or claude.ai/code) can start sessions
  that run on the PC. Its screen output goes nowhere (it redraws a status line several times a
  second); the link to open it comes from Claude's own `~/.claude/projects/<folder>/bridge-pointer.json`,
  and only while that names the running server. It stays on until turned off, and needs the PC awake.
  The sessions are only reachable from the Claude account signed in on the PC.
- **Gemini on your phone** runs `agy remote-control start --session` (the `antigravity-cli-daemon`
  user unit), so [antigravity.google.com](https://antigravity.google.com) on your phone can start
  sessions that run on the PC under its Antigravity instance name (read from
  `~/.gemini/config/config.json`, or overridden via `gemini_name`). Turning it off runs
  `agy remote-control stop`. Needs the PC awake and the same Google account signed in.
- **Usage** shows the limits Omarchy's Agents bar widget writes to
  `~/.local/state/omarchy/agents/usage/`, for agents that are signed in and have limits. An agent
  that only repeats limits another one shows (Grok Bot, which shares Grok's pool) is left out.

## Waking the PC

Couch Command runs on the PC, so it's gone while the PC sleeps. A phone's browser can't send a
wake packet, so a Wake-on-LAN app does it: MAC `18:c0:4d:8f:1e:28`, broadcast `10.0.0.255`, port 9,
on the home Wi-Fi (not over Tailscale: a sleeping PC isn't on the tailnet). Couch Command answers
again a few seconds after the PC wakes.

What makes it work (set up 2026-11-29):
- NetworkManager: `nmcli connection modify "Wired connection 1" 802-3-ethernet.wake-on-lan magic`
  (undo: `... wake-on-lan default`).
- The PCIe root port in front of the Intel NIC (`0000:00:1b.2`, ACPI `RP19`) may wake the PC:
  `/etc/udev/rules.d/90-wake-on-lan-rp19.rules` (undo: delete it and reboot).
- Waking from a full shutdown (not sleep) also needs the BIOS's wake-on-LAN / "Power On By PCI-E"
  on and ErP off.

## Peak

The card talks to the QuickPuff daemon over its socket (`$XDG_RUNTIME_DIR/quickpuff.sock`,
or `QUICKPUFF_SOCKET` if set) and shows the state, chamber temperature (in QuickPuff's units),
the countdown while preheating or ready, battery and the four heat profiles.

- Tap a profile to pick it. Profiles lock while the Peak heats or cools down, like QuickPuff's scroll-to-switch.
- **Stop** shows only while it preheats or is ready.
- **Peak lights** (folded under the card; it remembers whether it's open) mirrors QuickPuff's Lights tab:
  lantern, brightness, stealth mode, turn-off timer, the current profile's color and color cycle
  (style, palette, speed, react to inhales), lantern colors (theme, album art, dance to the music)
  and applying one of My lights. Saving, renaming and deleting lights stay in QuickPuff.
  Changes show at once and snap back with a message if they fail; sliders and quick taps are sent
  once they settle. Lights can change mid-session.
- **The phone can't heat the Peak.** couchd has a fixed list of QuickPuff commands (status, profile, stop
  and the lights ones), each sent from its own route with its own checks:

  | Route (`POST` unless noted) | Sends | Takes |
  | --- | --- | --- |
  | `GET /api/peak` | `status` | |
  | `/api/peak/profile` | `set_profile` | `index` 0-3 (refused while heating) |
  | `/api/peak/stop` | `stop_heat` | |
  | `/api/peak/lantern` | `start_lantern` / `stop_lantern` | `on` (true/false) |
  | `/api/peak/brightness` | `set_brightness` | `level` 0-255 |
  | `/api/peak/stealth`, `/theme-light`, `/music-light`, `/visualizer` | `set_stealth`, `set_theme_light`, `set_music_light`, `set_visualizer` | `on` |
  | `/api/peak/lantern-timeout` | `set_lantern_timeout` | `seconds`, one of QuickPuff's stops (1 min to 8 h) |
  | `/api/peak/color` | `set_profile_color` | `index`, `hex` `#rrggbb` |
  | `/api/peak/cycle` | `set_profile_cycle` | `index`, `style`, 1-6 `colors`, `tempo` (clamped 0.1-1), `inhale` |
  | `/api/peak/light` | `apply_saved_light` | `index`, `id` of a light QuickPuff lists right now |

  Nothing from the phone becomes a command name, and there is no heat button or route.
- It polls about once a second while the Peak heats, every few seconds otherwise, and not at all
  while the page is hidden. Reaching Ready buzzes the phone and flashes the card.
- Without QuickPuff the card isn't shown. A Peak that's off, resting or on another computer gets a quiet line.

## Run

```sh
systemctl --user enable --now couch-command    # via ~/.config/systemd/user/couch-command.service
python3 couchd.py pin          # the PINs that sign in
python3 couchd.py pin --new    # new PIN; drops extra PINs, signs every phone out
python3 couchd.py pin --add 1234      # also accept another PIN (--remove to drop it)
python3 couchd.py devices             # list signed-in phones (--revoke ID|all to sign out)
```

Open `http://<pc-ip>:8787` on the phone and use "Add to Home screen".
The firewall needs the port open to the LAN:

```sh
sudo ufw allow from 10.0.0.0/24 to any port 8787 proto tcp
```

## Auto-update

`couch-update` keeps the PC on the newest Couch Command from GitHub, so a change pushed from
anywhere (the phone included) goes live by itself. Turn it on once, at the desk:

```sh
cd ~/Work/couch-command && git pull && python3 couch-update install
```

Every 2 minutes a user timer (`couch-update.timer`) runs `couch-update check`. When GitHub has
a new commit, it goes live only if:

- this checkout has no uncommitted changes and no commits GitHub lacks (it only fast-forwards;
  work at the desk is never overwritten),
- the new commit's own tests pass, run in a throwaway copy before the checkout is touched,
- no scene is running (couchd tells 127.0.0.1 `busy` in `/api/me`); otherwise it waits for the next check,
- couchd answers on 127.0.0.1 after the restart. If it doesn't, the checkout goes back to the
  commit it was on and couchd restarts on that.

A commit that fails is held back and not tried again; the next push is. A couchd that was
stopped on purpose stays stopped (it starts on the new code next time).

```sh
python3 couch-update status          # last check, last update, anything held back
python3 couch-update check --retry   # try a held-back commit again
python3 couch-update remove          # turn it off
journalctl --user -u couch-update    # the full log
```

The PC has to fetch from GitHub without a password prompt (install checks this first);
with the GitHub CLI: `gh auth login`, then `gh auth setup-git`.

## Security

- Answers only private and loopback addresses.
- 4-digit PIN with lockout: 5 wrong per phone, or 20 in total, per 10 minutes.
- Sign-in gives an HttpOnly, SameSite=Strict cookie. Only its SHA-256 is stored, in
  `~/.local/state/couch-command/config.json` (mode 600).
- POSTs need an `X-Couch: 1` header. Every action is a fixed command; nothing from the phone reaches a shell.
- **A signed-in phone can use the PC's mouse and keyboard** (the PC tab): anything you could do
  sitting at the desk, it can do. That's the same trust the PIN already gives (launching games,
  the TV), but keep the PIN to people you'd hand your keyboard to. The phone only sends numbers,
  a button, a key from a short list, or text typed key by key; moves and text are capped.
- QuickPuff: only this user's daemon (checked with `SO_PEERCRED`); answers are capped at 1 MiB a line
  and time out after 5 s (status) or 10 s (profile, stop).

## Config

In `~/.local/state/couch-command/config.json`:

- `pc_input`: the TV input the PC is on (`HDMI_2`).
- `streamer_input`: the TV input the Google TV Streamer is on (`HDMI_1`).
- `ps5_input`: the TV input the PS5 is on. Found by itself: the LG names that input after the PS5
  over HDMI-CEC ("PS5", "PlayStation 5"), and the last one seen is kept here for when the PS5
  rests and the name goes away. Set it by hand (`HDMI_3`) if the TV never names it.
- `claude_dir`: where Claude Remote Control runs (`~/Work`).
- `claude_mode`: its permission mode for new sessions (`auto`; also `default`, `acceptEdits`,
  `plan`, `dontAsk`, `bypassPermissions`).
- `gemini_name`: optional instance name for Gemini / Antigravity Remote Control (empty keeps
  `agy`'s saved or generated hostname).

The display flag and audio profiles match `~/.local/bin/video-toggle-tv` and `audio-toggle-tv`.

## Test

```sh
python3 -I tests/test_couchd.py
python3 -I tests/test_update.py
```
