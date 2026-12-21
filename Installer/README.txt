MOZA BRIDGE - drive the Laguna Seca VRChat world with a racing wheel
=====================================================================

LegendaryCard - Bridge reads your wheel, pedals and shift paddles from Windows and sends them to
VRChat as OSC input, so you can drive the cars in the Laguna Seca world. It also plays the
world's force feedback (steering weight, kerbs, grass) on the wheelbase.
It was made for Moza wheelbases; other wheels that Windows can see usually work too.


FIRST TIME
----------
1. Turn on OSC in VRChat (once): open the Action (radial) menu > Options > OSC > Enabled.
2. Switch the wheelbase on, then start "LegendaryCard - Bridge" from the Start menu.
3. Open the Controls tab and click "Set" next to each control, then move it:
   - Steering: turn fully left, fully right, then back to the centre.
   - Throttle and Brake: press the pedal fully, then let go.
   - Upshift and Downshift: pull the paddle (you can skip these).
   - Clutch paddle(s): pull fully and let go (optional). Pulled past halfway, the clutch opens:
     rev the engine and let go for a faster launch or a clutch kick.
   Each setting is saved straight away.
4. In VRChat, sit in a car's driver seat, turn on "SIM WHEEL" on the car's button box, and
   drive. The Drive tab shows what the bridge is sending.

The wheel only drives while you sit in a car. Out of the car the bridge sends nothing, so
the wheel and pedals can't walk or turn your avatar. Closing the bridge releases every
input in VRChat and takes the force off the wheel.


WHEEL BUTTONS
-------------
The Wheel buttons tab puts car functions on your wheel's buttons: click "Set", then press
the button. You can map everything on the car's button box, TC long / lat / power +/-,
front and rear anti-roll bar +/-, brake bias +/-, brake migration +/-, ABS on/off, ABS +/- (the safety car), flash headlights (only at
night) and the pit limiter (60 km/h) on/off. They work while you sit in the car with SIM WHEEL on; +/- buttons repeat while held, and the car's screen shows
the new value.

"Live wheel input" at the bottom of that tab shows every button you press, with its number and its
function - or that it is still free. The app can only be open once: opening it again shows the open window.


FORCE FEEDBACK EFFECTS
----------------------
Besides the steering force and kerb/grass rumble, the wheel plays an engine vibration that
follows the revs, a buzz when the brakes start to lock up and a short buzz on every gear
change. Set their strength (or turn them off at 0 %) and the engine buzz pitch on the Force
feedback tab.
Tyre weight makes the rim heavy when the car is parked or crawling; Road grain is the fine roughness
of the asphalt. If the parked weight is missing on a Moza, check that the friction setting for games in
Pit House is not at 0.


SUGGESTED WHEEL SETTINGS (Moza Pit House)
-----------------------------------------
- Wheel rotation 540-900 degrees.
- Game force feedback on (strength above 0). Start with max torque 50-70 %, a little damper
  and friction (10-20 %), and only a light centring spring: the world provides centring.
- Calibrate the pedals in Pit House first, so they use their full range.
Force feedback strength, rumble and the rest can be changed live on the Force feedback tab.


IF SOMETHING DOESN'T WORK
-------------------------
- Nothing happens in VRChat: OSC is off (step 1), or another OSC program uses port 9000.
  Close the other OSC tools and restart VRChat.
- Wheel not found: press Win+R, type joy.cpl and press Enter. If the wheel isn't listed
  there, check power, the USB cable and Pit House.
- Steering or a pedal is reversed: use the invert options on the Steering & pedals tab, or
  set the control again on the Controls tab.
- No force feedback: sim-wheel mode must be on in the car, and no other racing game may be
  running (it would hold the wheel's force feedback).
- "No force feedback device" on the Force feedback tab: the text after it says why. Press Test to
  look again without restarting. Logitech wheels (G29, G920, G923) need Logitech G HUB (or the
  older Logitech Gaming Software) installed; on a G29, set the switch on the
  wheel to PC (no PC position: try PS4, then PS3) and plug it in again.
- "axes 0 ... invalid parameter" with a G29: the Logitech driver on that PC is damaged. From 1.5.1 the
  bridge then drives the G29 directly over USB ("direct USB" in the device name). If the wheel pulls the
  wrong way there, tick Invert direction.
- The Log tab shows everything the bridge reports.

Windows may show "Windows protected your PC" the first time, because the program isn't
digitally signed. Click "More info", then "Run anyway".


UPDATES
-------
The app looks on GitHub when it starts and downloads a newer version by itself. You get it the next
time you open the app, or at once with the gold Restart button. Switch it off on the Drive tab.


YOUR SETTINGS
-------------
They are saved in moza_bridge_config.json in the install folder
(%LOCALAPPDATA%\Programs\LegendaryCard - Bridge). Uninstalling keeps this file, so reinstalling or
updating keeps your calibration. Delete it to start fresh.
