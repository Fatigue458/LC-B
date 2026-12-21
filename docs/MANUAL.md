# LegendaryCard - Bridge (wheel -> VRChat car)

Lets you drive the car in the VRChat world with your Moza wheelbase and pedals.
The bridge reads the wheel and pedals from Windows and sends VRChat's standard
OSC input messages (`/input/Horizontal` steering, `/input/Vertical` throttle - brake,
`/input/Jump` upshift, `/input/UseLeft` downshift). It only needs Python 3 (already on this
PC); on its first start the .bat also installs two small packages for force feedback
(see below).

## One window: LegendaryCard-Bridge.exe (recommended)

Double-click **`LegendaryCard-Bridge.exe`**. It is a single file that needs no Python, and force feedback
(SDL2) is built in. To use it on another PC, copy just the exe. It keeps
`moza_bridge_config.json` next to itself and creates it the first time you set a control.
Windows SmartScreen may warn on the first start because the exe is not signed: click
"More info", then "Run anyway". `LegendaryCard Bridge.pyw` opens the same window from the Python source.
To rebuild the exe after code changes, run `Build LegendaryCard-Bridge.exe.bat` (it uses `.build_venv`).

The app can only be open once: opening it again brings the open window to the front.

**Installer for other people:** `dist\LegendaryCard-Bridge-Setup-<version>.exe` is the file to share. It
installs per user (no admin) into `%LOCALAPPDATA%\Programs\LegendaryCard - Bridge`, with a Start menu entry,
an optional desktop shortcut and an uninstaller in Windows' Apps list, and ships no config. To
rebuild it, first rebuild the exe (above), raise `AppVersion` in `Installer\LegendaryCard-Bridge.iss`, then
run `Installer\Build installer.bat` (needs Inno Setup 6). `Installer\README.txt` is the short
guide that is installed with it.

The look - dark slate in a gold card frame, new in 1.5.0 - was designed by Gemini. It is drawn by `bridge_theme.py`;
its pictures are in `bridge_art.py`.

Everything is in one window, with no console window and no separate force feedback window:

- **Drive**: live steering, throttle, brake, force feedback and shift counters, plus the VRChat
  OSC, controller, VRChat log and deadzone status.
- **Controls**: click **Set** next to a control and move it to bind or re-calibrate it. This
  replaces the console wizard, and a change is saved at once. Nothing is sent to VRChat while you
  set a control.
- **Steering & pedals**: wheel travel to full lock, steering and brake curves, deadzones,
  inverts, and VRChat deadzone compensation (- / + / None / Auto).
- **Force feedback**: the force feedback sliders (applied live), Test and Defaults.
- **Log**: every message the bridge writes.

**Wheel inputs only while you sit in a car.** Out of the car the bridge sends nothing, so the
wheel, pedals and paddles cannot walk, turn or jump your avatar. The world writes `[LSSEAT] 1`
to VRChat's log when you get in (and once a second while you sit), and `[LSSEAT] 0` when you get
out; the Drive tab shows **In the car: Yes / No**. If nothing reaches the world (for example an
older world build without these lines), untick **Only send wheel inputs while I sit in a car** on
the Drive tab (console: `--no-seat-gate`). Inputs stop about 3 s after the lines stop, for
example when you leave the world.

**Save** keeps the settings in `moza_bridge_config.json`, and closing the window also saves them.
Closing always releases every input in VRChat and takes the force off the wheel. Force feedback
uses the libraries in `.venv`; on a new PC, run `Start LegendaryCard Bridge.bat` once to install them.
The console version below still works the same way.

## Quick start (console version)

1. **Enable OSC in VRChat** (once): open the Action (radial) menu -> Options -> OSC -> **Enabled**.
2. **Switch the wheelbase on**, then double-click **`Start LegendaryCard Bridge.bat`**.
3. **Calibrate** (first start only). Follow the prompts:
   - centre the wheel, press Enter, then turn fully left, fully right, back to centre;
   - press the throttle fully and release; press the brake fully and release;
   - pull the upshift paddle, then the downshift paddle (or press Enter to skip them).
   Each step finishes by itself. Check the summary, then press Enter to save, or type a
   step number to redo it.
4. **Sit in the car** and drive. The bridge window shows a live line with what it is sending.
5. **To stop**, press Ctrl+C or close the window. The bridge always sends "everything
   released" first, so nothing stays stuck in VRChat.

The VRChat window does **not** need to be focused - OSC works in the background.
While the bridge runs, the wheel and pedals also move your avatar when you are *not* in
the car, so close it when you are done driving.

## Suggested Moza Pit House settings

- **Wheel rotation: 540-900 degrees.** By default half of the wheel's travel gives full
  steering lock (900 degrees -> full lock at 225 degrees each way; 540 -> 135). Change
  `steering_range_fraction` if you want it quicker (smaller) or slower (up to 1.0).
- **Without force feedback, add a centring spring** (and a little damping), otherwise the
  wheel just stays where you leave it. With force feedback see the settings further down.
- Calibrate the pedals in Pit House first so they use their full range.

## Good to know

- **Throttle and brake share one VRChat axis** (`throttle - brake`). You cannot hold both:
  pressing them together just cancels out. Reverse: stand still and pull the down paddle twice (N, then R).
- The cars are always manual and start in neutral: pull the up paddle for 1st gear. Downshift is sent as
  a *left-hand* Use, so mouse clicks / right-hand clicks on the dashboard never downshift.
- Windows only shows this program 6 axes and 32 buttons per device. If a paddle is not
  noticed during calibration, skip it and check with `--monitor`.

## Centre deadzone (steering feels dead around the middle)

VRChat treats `/input/Horizontal` like a thumbstick: small values are ignored (and the rest
may be stretched). So the first few degrees of wheel do nothing. The bridge fixes this by
sending small steering values a little bigger: `sent = c + (1 - c) * |steering|` (with the
sign; exact 0 stays 0), where `c` is `osc_deadzone_compensation`.

- **Automatic (default, `auto_deadzone: true`):** while you drive with sim-wheel mode on,
  the world writes the steering value it *received* into VRChat's log. The bridge compares
  that with what it sent, works out VRChat's deadzone and whether VRChat stretches the rest
  or just cuts it off, applies the matching `c` and saves it to the config, so it is right
  from the start next time. It learns from moments when steering is held still for a moment
  *without* pressing a pedal (or while parked). The status line shows e.g.
  `DZ 0.100 auto [VRC 0.100 rescale]` = compensation in use, and what was measured
  (`?` = still unsure; `r` / `radial` = VRChat's deadzone also depends on throttle, then the
  bridge compensates steering and throttle together).
- **Quick measurement:** `"Start LegendaryCard Bridge.bat" --probe-deadzone` - sit in the driver's
  seat with sim-wheel mode on and the car **parked**. It sends a slow steering staircase
  (0 -> 0.3 -> 0 -> -0.3 -> 0, about 20 s; pedals 0, the wheel is not read), prints sent vs
  received, the result, and saves it.
- **By hand** (keys in the bridge window while driving): `]` / `[` = compensation +/- 0.01,
  `0` = none, `S` = save to the config, `A` = auto on/off (a key press pauses auto).

## Force feedback

The world sends the steering force it computes (tyres, self-centring, kerbs, grass) and the
bridge plays it on the wheelbase: a steady pull for the steering force plus a ~30 Hz
vibration for kerbs and grass. It also sends the engine revs and how close the brakes are to
locking, for two more vibrations:

- **Engine vibration** (20 %): a buzz whose pitch follows the revs, stronger on the throttle,
  stuttering on the rev limiter. A wheelbase ignores very small vibrations, so from 10 % up the buzz
  starts at a level you can feel (9 % of the base's force) and the slider adds to that; below
  10 % that minimum fades in, so 1 % is only a faint buzz. **Engine vibration pitch** (60 Hz) is its frequency at the redline; lower
  revs scale down from it (60 Hz -> about 11 Hz at idle). Lower = coarser, less buzzy.
- **Brake lock-up** (35 %): a 40 Hz buzz that starts as the brake force nears the tyres' grip
  (85 % of it) and is full when a wheel locks or ABS is working; the fronts are felt more than
  the rears.
- **Gear shift kick** (35 %): on every gear change (paddles) a short
  40 Hz buzz burst, about 120 ms, fading out. It is a vibration only: it never pushes or pulls the
  rim, and it stays under the max force.

All three need the world version that sends them (older worlds simply give none).

Two more are made by the bridge itself from the car's speed, the surface and the rim angle (1.6.0, any world version):

- **Tyre weight** (50 %): parked and crawling, the rim is heavy to turn and springs back a little; gone at 18 km/h, where the
  steering force takes over. Driving, quick movements feel thicker. The heavy part is the wheelbase's own friction effect; a base
  without one gets a gentler drag.
- **Road grain** (50 %): fine, uneven roughness while the tyres roll on asphalt, and while you turn the rim when parked.
  Nothing moves the rim while the car and your hands are still. Both follow **Strength** and stay under the max force.
  `ffb_wheel_degrees` (900) in the config is the wheel's full rotation; set it if yours is very different.

- **Turn on sim-wheel mode in the car**; force feedback only runs while you sit in the
  driver's seat in that mode. Leaving the car or switching it off fades the force out.
- **Pit House:** game force feedback must be on (game FFB strength above 0, e.g. 100 %).
  Suggested to start: max torque limit 50-70 %, a little natural damper and friction
  (10-20 %), and *less* centring spring than without force feedback, since the world now
  provides the centring.
- **Settings window:** while the bridge runs, a small "Laguna Seca - Force Feedback" window
  is open next to it. Every change applies immediately, while you drive:
  - **Force feedback on** / **Invert direction** (the wheel should pull back towards the
    centre in a corner; if it pushes outwards, tick Invert).
  - **Strength** (50 %), **Max force** (hard cap, 80 %), **Kerb / grass rumble** (30 %),
    **Rumble frequency** (30 Hz), **Smoothing** (20 ms; more = softer, slower) and
    **Minimum force** (0 %; raise it a little if small forces feel dead around the centre).
  - **Test** pushes the rim right, then left (only while the car isn't sending force
    feedback, e.g. parked or in the menu). **Defaults** restores the values above.
    **Save** writes them to `moza_bridge_config.json` for next time.
  - The live bar shows the force being sent and the device in use. Closing the window keeps
    the current values; the bridge keeps running. Don't want it? Start with
    `--no-ffb-window` or set `"ffb_window": false`.
- **Strength without the window** (in `moza_bridge_config.json`): `ffb_gain` 0.5 (= 50 % of
  the base's maximum), `ffb_rumble_gain` 0.3, `ffb_max` 0.8 (hard cap on everything),
  `ffb_invert`.
- **Test it:** `"Start LegendaryCard Bridge.bat" --ffb-test` pulls gently (15 %) right, then left,
  then rumbles briefly - it asks you to hold the wheel first. `--ffb-info` shows what the
  device supports without moving it.
- **How it gets here:** a VRChat world cannot send OSC, so the world writes `[LSFFB]` lines
  into VRChat's log file (`%USERPROFILE%\AppData\LocalLow\VRChat\VRChat\output_log_*.txt`)
  and the bridge reads them as they appear. That adds some delay; the status line shows
  `log 30/s age 12ms` (lines per second, time since the last line), and the bridge prints the
  measured delay from steering to log line. If no line arrives for 0.25 s the force fades
  to zero within 0.1 s. It is fine for steering weight and kerbs, not for sharp crash
  jolts.
- **Turn it off:** `"ffb_enabled": false` in the config, or start with `--no-ffb`.
- It needs the `pysdl2` and `pysdl2-dll` packages: the .bat installs them on its first start
  into the `.venv` folder next to it. Without them (or without internet) the bridge simply
  runs without force feedback. While the bridge runs it owns the wheel's force feedback, so
  close it before starting another racing game.

## Wheel buttons (car functions on your wheel)

The **Wheel buttons** tab puts car functions on buttons of your wheel: click **Set**, press the
button. Available: everything on the car's button box (reset to pit, exit,
sim wheel/pad, fit seat, seat up/down/forward/back/left/right), **TC long / TC lat / TC power +/-**,
**front ARB +/-**, **rear ARB +/-**, **brake bias +/-**, **brake migration +/-**, **ABS on/off**, **ABS +/-** (the
safety car's 12 positions; on the other cars + is on and - is off), **flash headlights**
(night only) and **pit limiter on/off** (these, ABS +/- and seat left/right need the world version that has them). They work while you
sit in the car in sim-wheel mode; +/- buttons repeat every 0.4 s while held, and the car's screen
shows the new value for 2.5 s. Setup changes go through the car's setup stand, so they are synced
and SAVE on the stand keeps them.

**Live wheel input** at the bottom of that tab shows every button you press, also without sitting in a car: its
number, its function, or that it is still free. Its row in the list turns green, quick turns of a knob are counted
(x3), and the last three buttons stay listed. Switches that are always on only show up when you move them.

How it gets there: VRChat lets OSC press only a fixed set of inputs, so the bridge sends each
command as a short pattern on Grab left, Grab right and Drop left: "all three" to start, then
two symbols - about 0.36 s per command. A single grip on a VR controller can't trigger one. The
bindings are saved under `"commands"` in `moza_bridge_config.json`.

## Clutch paddles

On the **Controls** tab, **Clutch paddle** and **Clutch paddle 2** take your wheel's analog
clutch paddles (optional; either one works). The gearbox stays semi-automatic: pulled past
halfway, the clutch opens, so the engine revs freely with the throttle; let go and the clutch
slips and dumps those revs into the rear wheels - a faster getaway, or a clutch kick to break the
rear loose mid-corner. The bridge holds OSC Drop right while a paddle is pulled. Needs the world
version with clutch support.

## Settings

Edit `moza_bridge_config.json` (next to the script) with Notepad, then restart the bridge.

| Setting | Default | Meaning |
|---|---|---|
| `steering_range_fraction` | 0.5 | Part of the wheel's travel that gives full lock |
| `steering_deadzone` | 0.0 | Dead area around centre (0-0.9) |
| `steering_gamma` | 1.0 | Above 1 = gentler near centre |
| `throttle_deadzone`, `brake_deadzone` | 0.02 | First bit of pedal travel that is ignored |
| `brake_gamma` | 1.0 | Above 1 = softer initial bite |
| `invert_steering`, `invert_throttle`, `invert_brake` | false | Flip a control |
| `rate_hz` | 120 | How often the wheel is read |
| `host`, `port` | 127.0.0.1, 9000 | Where VRChat listens for OSC |
| `keepalive_s`, `shift_min_pulse_ms` | 0.25, 60 | Resend interval; shortest shift pulse |
| `osc_deadzone_compensation` | 0.0 (then measured) | Pushes steering past VRChat's deadzone (0-0.5) |
| `auto_deadzone` | true | Measure and apply the compensation automatically |
| `osc_deadzone_radial` | false | Set by the measurement if VRChat's deadzone includes throttle |
| `ffb_enabled` | true | Force feedback on/off |
| `ffb_gain`, `ffb_rumble_gain`, `ffb_max` | 0.5, 0.3, 0.8 | Force, rumble, hard cap (fractions of max) |
| `ffb_invert` | false | Flip the force direction |
| `ffb_rumble_hz` | 30 | Rumble frequency |
| `ffb_engine_gain` | 0.2 | Engine vibration strength (0-1; 0 = off) |
| `ffb_engine_hz` | 60 | Engine vibration frequency at the redline (15-120 Hz) |
| `ffb_lock_gain` | 0.35 | Brake lock-up vibration strength (0-1; 0 = off) |
| `ffb_shift_gain` | 0.35 | Gear shift kick strength (0-1; 0 = off) |
| `ffb_smoothing_ms` | 20 | Smoothing of the force (0-150 ms) |
| `ffb_min_force` | 0.0 | Minimum force for small torques (0-0.3), against a wheel's dead spot |
| `ffb_window` | true | Show the force feedback settings window while driving |
| `ffb_device_name` | "" | Use the FFB device whose name contains this text (default: the MOZA base) |
| `vrchat_log_dir` | "" | Where VRChat's logs are (default: the normal folder) |

## Other commands

Easiest: add the option after the .bat name, e.g. `"Start LegendaryCard Bridge.bat" --ffb-test`
(that uses the `.venv` Python, which has the force feedback packages). Or open a terminal in
this folder and use:

| Command | What it does |
|---|---|
| `python moza_osc_bridge.py --calibrate` | Run the calibration again |
| `python moza_osc_bridge.py --list` | Show the controllers Windows can see |
| `python moza_osc_bridge.py --monitor` | Live raw axis/button values (find out what is what) |
| `python moza_osc_bridge.py --test` | Send a fake steering sweep and pedal pulses, no wheel needed |
| `python moza_osc_bridge.py --probe-deadzone` | Measure VRChat's steering deadzone (parked car) |
| `python moza_osc_bridge.py --ffb-info` | Show the force feedback device (nothing moves) |
| `python moza_osc_bridge.py --ffb-test` | Gentle force feedback test (asks first) |
| `python moza_osc_bridge.py --selftest` | Check the program itself |
| `python moza_osc_bridge.py --help` | All options (most settings can be overridden for one run) |

## Troubleshooting

- **Nothing happens in VRChat.** OSC is disabled (step 1), or another OSC program has taken
  port 9000 so VRChat cannot receive - close other OSC tools and restart VRChat. If the
  bridge says `NO LISTENER`, VRChat is not running or OSC is off. Try `--test`: outside the
  car your avatar should walk and strafe by itself.
- **Steering is reversed.** Set `"invert_steering": true`, or recalibrate and make sure you
  turn left first.
- **A pedal is reversed or does nothing.** Recalibrate (`--calibrate`); or use the
  `invert_throttle` / `invert_brake` settings.
- **Wheel not detected.** Press Win+R, type `joy.cpl`, Enter ("Set up USB game
  controllers"). If the wheel is not listed there, check power, USB and Pit House. The
  bridge keeps looking every 2 seconds, and waits if the wheel is unplugged while driving.
- **Avatar or car keeps moving after a crash of the bridge.** Start the bridge and close it
  again - it sends zeros on start and on exit.
- **Settings file broken.** The bridge offers to recalibrate; or just delete
  `moza_bridge_config.json`.
- **Status says `log: not found` / `log: no [LSFFB] yet`.** VRChat is not running, writes
  its logs elsewhere (set `vrchat_log_dir`), or you are not in the driver's seat with
  sim-wheel mode on. Without these lines there is no force feedback and no deadzone
  measurement (the saved compensation still applies).
- **`FFB off - pysdl2 ... not installed`.** Start via the .bat (not `python ...`). If the
  install failed earlier, delete `.venv\ffb_install_failed.txt` (or the whole `.venv`
  folder) and start the .bat again while online.
- **`FFB no device`.** Check `--ffb-info`. Pit House must be able to see the base; another
  program (a racing game) may be holding the force feedback - close it. If the base has an
  unusual name, set `ffb_device_name`.
- **Force feels late or steps.** Look at `age` in the status line: if it often shows
  hundreds of ms, VRChat writes its log in bursts; lower `ffb_gain` and rely on Pit House
  damping. Force too strong or oscillating: lower `ffb_gain` / `ffb_max`, add damper.
- **Wheel pulls the wrong way.** `"ffb_invert": true`.
- **Steering still dead in the middle / too twitchy.** Run `--probe-deadzone`, or adjust
  with `[` / `]` while driving and press `S`. Reset with `0`.
