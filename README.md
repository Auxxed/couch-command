# Couch Command

A phone remote for the living room, served from the PC on the home network.

- **Remote:** LG TV power, volume, inputs, d-pad and typing. Streamer app buttons.
  Everything goes through the `auxxed.tvremote` bar plugin (`omarchy-shell tv ...`),
  so the TV and Streamer each keep a single connection.
- **Games:** Steam games, Steam shortcuts (non-Steam games) and Lutris, newest played first.
  Each one plays on the TV or at the desk.
- **Game Night:** wakes the TV, turns on the TV as a display, switches the TV to the PC,
  moves sound to the TV and opens the game (or Big Picture) there.
  **Back to desk** reverses it and switches the TV back to the Streamer.
- **Peak:** a Puffco Peak card under the Streamer apps, when QuickPuff runs on the PC (see below).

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
```

Open `http://<pc-ip>:8787` on the phone and use "Add to Home screen".
The firewall needs the port open to the LAN:

```sh
sudo ufw allow from 10.0.0.0/24 to any port 8787 proto tcp
```

## Security

- Answers only private and loopback addresses.
- 4-digit PIN with lockout: 5 wrong per phone, or 20 in total, per 10 minutes.
- Sign-in gives an HttpOnly, SameSite=Strict cookie. Only its SHA-256 is stored, in
  `~/.local/state/couch-command/config.json` (mode 600).
- POSTs need an `X-Couch: 1` header. Every action is a fixed command; nothing from the phone reaches a shell.
- QuickPuff: only this user's daemon (checked with `SO_PEERCRED`); answers are capped at 1 MiB a line
  and time out after 5 s (status) or 10 s (profile, stop).

## Config

In `~/.local/state/couch-command/config.json`:

- `pc_input`: the TV input the PC is on (`HDMI_2`).
- `streamer_input`: the TV input the Google TV Streamer is on (`HDMI_1`).

The display flag and audio profiles match `~/.local/bin/video-toggle-tv` and `audio-toggle-tv`.

## Test

```sh
python3 -I tests/test_couchd.py
```
