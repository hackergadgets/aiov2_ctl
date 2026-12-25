# GPS

The AIO board's GPS receiver is on its own rail. The `gps` feature of the installer installs `gpsd`, which reads the receiver for the Ops app and the Ops console.

## Switching it on

```bash
aiov2_ctl GPS on
aiov2_ctl GPS off
```

Or tap the GPS rail in the tray or the Ops app, or press `G` in the app. The rail is off at boot unless you choose otherwise:

```bash
sudo aiov2_ctl --boot-rail GPS on
```

A first fix can take several minutes, and may not come at all indoors.

## If the GPS is slow to start or seems silent

`gpsd` works out the receiver's speed by listening. While the GPS rail is off there is nothing to hear, so it tries other speeds, and it can stay lost for half a minute after the rail comes on. Tick **Steady GPS** in the installer to fix it at the right speed. On Shane's uConsole the GPS was then heard about a second after power on, every time.

```bash
sudo aiov2_ctl --install --only gpsspeed
sudo aiov2_ctl --uninstall --only gpsspeed
```

It applies to every GPS that `gpsd` reads. Leave it off if you also use a serial GPS that runs at a speed other than 9600.

## Choosing the satellites

The receiver on the AIO v2 is a GP-02, built on a CASIC AT6558R chip. It starts on GPS with GLONASS. It can use GPS with BeiDou instead, which may see more satellites where you are.

```bash
aiov2_ctl --gps-systems
aiov2_ctl --gps-systems beidou
aiov2_ctl --gps-systems default
```

The first command shows what is chosen and what the receiver is on now. The receiver forgets the setting when its rail goes off, so the choice is kept and sent again each time the GPS rail comes on. The fix can drop out for a moment while it changes over. If the receiver ignores the first try, it says so: switch the GPS rail off and on and the choice is set then. `default` goes back to leaving the receiver alone, which is how it starts. The same three choices are on the GPS tab, under Live.

This goes through `gpsd`, so `gpsd` has to be running. Thanks to OXOOOOX for sharing the command and to vileer for finding why it starts on GLONASS, both [on the ClockworkPi forum](https://forum.clockworkpi.com/t/uconsole-aio-v2-rtl-sdr-lora-gps-rtc-usb-hub-usb-3-0-rj45-ethernet/20800?page=5).

## In the Ops app

The GPS tab is there while the GPS rail is on. Its pages are Live, Track, Back, Propagation, and Sun and places.

### Live

- Fix, position, speed and accuracy.
- A sky plot: each satellite by where it is in the sky, overhead in the middle and the horizon on the rim.
- A signal bar per satellite. Green bars are the ones used in the fix.
- **Copy coordinates** puts the position on the clipboard.
- **Grid square** shows your six character Maidenhead locator while there is a live fix. **Copy grid square** puts it on the clipboard, ready to paste into WSJT-X, JS8Call, Pat or any other program that asks for one. The app does not change another program's settings.
- Save a waypoint: one line is added to `~/aiov2-captures/waypoints.csv`.
- **GPS time** shows where the uConsole's clock is getting its time. The controls that change it appear with **Settings > Mesh and GPS > GPS time discipline** on. See [GPS time](Ops-App#gps-time). This is bench tested.
- **Check clock** compares the board's hardware clock with GPS, and **Set clock from GPS** sets it. In a terminal these are `aiov2_ctl --rtc` and `sudo aiov2_ctl --rtc-from-gps`.

The app only talks to `gpsd` while this tab is showing.

[![GPS, Live, indoors before a fix](img/app/tab-gps-live.webp)](img/app/tab-gps-live.webp)

The picture was taken indoors, a minute after the rail came on, so there is no fix yet.

### Track

- The position in four forms: decimal degrees, degrees and minutes, degrees minutes and seconds, and a Maidenhead locator. **Copy position** puts it on the clipboard.
- A track recorder. It is off until you turn its switch on. While on, it writes where you go to a GPX file in `~/aiov2-captures/gps`. The first usable fix is saved straight away. Ops saves again every 20 new points or about 30 seconds after the first unsaved point, whichever comes first. It also saves when you stop or leave GPS. Stopping without a usable fix writes no file. If the final save fails, keep Ops open and turn the switch on to retry.
- Trip figures and a north-up trace of the track with a scale bar. There are no map tiles and nothing is fetched.
- The waypoints saved on the Live page, newest first.

[![GPS, Track](img/app/tab-gps-track.webp)](img/app/tab-gps-track.webp)

Track and waypoint files are private to your account (mode 600) and never leave the uConsole.

### Back

Choose the start of the recorded walk or a saved place. **Mark start here** saves a place only with a live fix. The compass checks again when you press the button.

The arrow is relative to your direction of travel while there is enough recent movement. With recording off, Back keeps up to eight recent points in memory for the arrow. They are never written to the track and are cleared when you leave Back or lose the fix. When you stop, it shows a bearing from north. If the receiver loses its fix, the link drops or the reading is more than five seconds old, any remaining direction and distance are labelled as coming from the last known position. Invalid coordinates give no arrow. The compass is bench tested.

### Propagation

A rough guide to the amateur short wave bands. It shows the solar flux, the K-index and the A-index, rates 80/40 m, 30/20 m and 17 to 10 m as good, fair or poor, and says how close you are to the grey line.

The figures come from the US space weather service, NOAA SWPC. Opening the page fetches them when you are online and the saved copy is more than three hours old, and **Refresh** fetches them now. Offline it shows the saved copy with its age. Your position is not sent. It is a rule of thumb, not a forecast.

### Sun and places

- Sunrise, sunset and the length of daylight today for the current fix, in the uConsole's time zone. Where the sun does not rise or does not set, it says so.
- The phase of the moon and how much of it is lit.
- Your saved waypoints and places, nearest first, with the distance and the bearing from true north.

It is all worked out on the uConsole, with no network. Sunrise and sunset are for a level horizon, so hills will change what you see. With no live fix the page says so and shows no times or distances.

## Where else the position is used

- **Wi-Fi Survey and Bluetooth** can keep a log with a position for each thing heard. The position is where the uConsole was, not where the network or device is. Both need the GPS rail on and a fix, and neither switches the rail for you.
- **Everything** stamps its readings with the position when there is a fix, and draws the uConsole's own track afterwards. See [Ops App](Ops-App).
- **The field log** (**Settings > Debug > Keep a local log**, on by default in the beta and off in the stable version) records the GPS reading every few seconds. It holds positions, so it is never put into a problem report.

## In the Ops console

The console shows a GPS panel when the rail is on. See [Ops Console](Ops-Console).

## PyGPSClient

`sudo aiov2_ctl --add-apps` installs PyGPSClient, a graphical tool for looking at the receiver in detail. See [Applications](Applications).

## If there is no position

- Check the rail: `aiov2_ctl --status`.
- Check the service: `systemctl status gpsd`.
- Go outdoors or near a window and wait a few minutes.
- Only one program should read the receiver's serial port directly. The app and console go through `gpsd`; PyGPSClient opens `/dev/serial0` itself.

## A lost fix or connection

Current-position actions need a live fix. A last-known position can remain visible after a drop. Wait for a new fix before using the position again. If gpsd drops or stops delivering data, leave the page open while the receiver reconnects.
