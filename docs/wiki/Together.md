# Together

[Together](https://to.gether.earth) is Shane's site about places and the people in them. It has a free API that needs no key and no account. This optional tab uses it.

It is off by default. Add it in **Settings > Features > Together**, or with:

```bash
sudo aiov2_ctl --install --only together
```

While it is off there is no tab, no timer and no request. `sudo aiov2_ctl --uninstall --only together` switches it off again.

## Place

Type a city, town or country and press **Search**. Highlight a result and press **Open** to see its local time, daylight, Moon, weather, climate, languages, currency and other facts.

**Find me** opens the nearest place to you. It needs a GPS fix. It is the only thing here that sends a position, it does so only when you press it, and it rounds the position to two decimals first. That is about a kilometre.

## Your own encyclopedia

What you open here is remembered on the uConsole, so it can be read and searched later with no network. The newest 60 places and world lists are kept, and older ones make room.

- **Save to encyclopedia** keeps the open place for good, as it is at that moment. Save it again to bring it up to date.
- **Look up on Wikipedia** fetches the summary of the open place, shows it above the other facts, and saves it. It sends Wikipedia the name of the place and nothing else. If it finds only a place of the same name somewhere else, it says there is no page. It is refused while radio silence is on.

Searching it also looks in the Kiwix books in your [Library](Library) tab, if you have any. The entries are private files in `~/.local/share/aiov2_ctl/encyclopedia`. **Settings > Accessibility > Squelch** says how much there is, and **Clear recent** there removes everything you did not save.

## Compare

Open a place, search for another, highlight it and press **Compare**. The tab works out the distance, both local times, the hours when it is between 08:00 and 22:00 in both, daylight, weather and what the two have in common.

## World

A quiet list of what has happened on Together in the last two hours: sunrises, sunsets, arrivals and weather. It names places, never people. It refreshes once a minute, and only while it is on the screen. Press Enter on a line to open the place it names.

## Listen

Open a place first. **Radio stations** and **KiwiSDR receivers** then list the nearest ones.

Playing a station or opening a receiver contacts it directly, not through Together, so its owner can see your internet address. The tab tells you this and asks each time. Stations play in the [Media player](Media-Player), so that feature has to be on. Receivers open in your browser. Addresses on private networks are refused.

## Signals

A signal tells Together what your uConsole can hear. It has its own switch and is off until you press **Start sending**. It is off again each time you open the app.

1. Open a place, then press **Use the open place**. Your GPS position is never used for this.
2. Tick what to include: mesh nodes, GPS, aircraft or ships. Nothing is ticked at first.
3. Read the exact text that will be sent, then press **Start sending**.

Signals hold counts, and whether the GPS has a fix. Together shows them as volunteer figures that are not checked. They never hold names, ids, positions or messages. The app sends one every ten minutes from what it already has, and never switches a radio or a service on to do it. Aircraft are counted while readsb is running. Ships are counted while the Map tab is listening for them.

A signal lasts 15 minutes. **Stop sending** removes it straight away. Changing the place or a tick also stops sending, so you always see a new signal before it goes.

Each signal carries a random token made on your device, so that only you can remove it. The token is kept in a file only you can read, and a new one is made after each removal.

To see signals from other stations, open the map on [to.gether.earth](https://to.gether.earth) and switch on **Volunteer stations sending signals**. Each place is an unnamed dot. Totals only show for a place once three or more devices are sending from it.

If the site ever stops taking signals, the tab says so and does not try again until you press the button.

## Nearby, Night sky and Globe

These work with no network, and nothing they use is sent anywhere.

- **Nearby** finds the nearest town to your GPS position, or a place by name. Its **Near me** key works on the kit and sends nothing, unlike **Find me** on the Place page. Cities come with the app. **Get all towns** downloads every town and village from the site, about 12 MB, after asking.
- **Night sky** shows the stars, constellations and Moon above the open place, or above your position. North is marked.
- **Globe** turns slowly with the real day and night edge. It is also one of the [screensavers](Ops-App).
- The nearest place also shows on the GPS tab's Live page, under the saved waypoints when one is selected, for the start of a walk recorded in Everything, and for the start of a wardrive or Bluetooth log chosen in **Files > Survey and wardrive logs**.

## On the Map and Home

- **Live now** on the Map tab shows how many people are on Together, by place. It appears once Together is installed, and is off until you tick it.
- The **World** tile for Home shows the latest moment the tab has fetched. Switch it on in the **Home tiles** card in **Settings > General**. Home itself never uses the network.

## Credits

Each page shows the credits that came with its answer. The full list is at [to.gether.earth/sources](https://to.gether.earth/sources). Nothing here is for navigation, safety or emergencies.
