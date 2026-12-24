# Saved Items

Two tabs for the things you keep: Favourites, your saved frequencies, channels and places; and Files, your captures and notes. Both are opt-in and off by default. Receive only: a frequency saved here is something to listen to, nothing keys a transmitter.

## Favourites

One plain list of everything you have saved, with an **Open** key that opens each item in the tool that suits it.

Turn the tab on in **Settings > Tabs**; it needs no hardware and no receiver.

The list is flat: every saved item across the groups, or one group picked under **Group**, each shown as its name (or its frequency or coordinates) and the group it belongs to. A band's channels are shown too, read only, as the engine only lets a band's channels be renamed, never removed one by one.

### Go

Select an item and press **Open**, or double-tap it. It opens in the right tab:

- A **place** (it carries a latitude and longitude) centres the **Map** tab.
- A **broadcast FM** station (WFM, 87.5 to 108 MHz) tunes the [Radio](Radio) tab.
- Any **other frequency** tunes the [SDR](SDR) tab.

If the matching tab is switched off, the list says so and does nothing else, so Favourites is safe whatever else is turned on.

### Add, rename, remove

- **Add frequency.** Type a frequency in MHz and an optional name (`145.5 Calling`). The mode is guessed from the frequency, and it lands in the Favourites group.
- **Rename.** Change the name of a saved item or a band channel.
- **Remove.** Delete a saved item. A band's channels cannot be removed one by one; delete the group in the [SDR](SDR) tab instead.

### Import, scan and learn

- **Import** reads bookmarks from SDR++, Gqrx, CHIRP and Spectral files, up to 2 MB. Only the receive frequency is kept from CHIRP.
- **Scan range** scans the selected saved range in SDR.
- **Learn RF** saves a summary of the Wi-Fi, Bluetooth and SDR levels heard at a saved place, after asking. It keeps device identifiers and names, on the uConsole only, uses readings that are already there and starts no radio. **Forget RF** removes it. This is bench tested.

One preferences store holds SDR stations, [Radio](Radio) presets and Favourites, including places. Older SDR station and FM preset files are imported once without deleting the original files. Changes to the shared list are reflected by the other views.

## Files

Browse your own captures and notes, open a text file to read it, rename or delete one, and jot a quick note. Files and [Media](Media-Player) use the same capture catalogue. Media lists audio and I/Q recordings and can play recorded audio, trim or delete recordings. Changes made through either view are reflected in the catalogue.

Turn the tab on in **Settings > Tabs**; it needs no hardware.

Pick a folder from the list at the top. The folders are the receiver's own output and a notes folder:

- SDR recordings (sound and raw I/Q)
- Satellite passes and images
- rtl_433 sensor logs
- Flock camera sightings, saved while the camera watch is on and the GPS has a fix ([shown on the Map](Offline-Maps))
- Sub-GHz survey captures
- Survey and wardrive logs
- Notes written here

Each folder lists its files newest first, with the size and how long ago each was touched. A folder with nothing in it says so. A field note saved beside a capture is shown against that capture rather than listed on its own.

### Open, rename, delete, note

- **Open.** A text file (`.txt`, `.md`, `.json`, `.jsonl`, `.csv`, `.log`, `.cfg` or `.ini`) opens in the reader below the list. Anything that is not a text file cannot be read here.
- **Field note.** Select a capture, including a binary recording, and choose Field note to read or edit its private text note. The note lives next to the capture as `<filename>.note.txt`.
- **Rename.** Rename one file and its attached note together. Folders are not renamed here.
- **Delete.** Confirm to delete the selected file and its attached note. The app tries shred first, then a random overwrite if shred is unavailable or fails. It reports any overwrite failure. On an SD card or other flash that is hygiene, not a forensic wipe, because wear levelling can keep old blocks the filesystem cannot reach. The tab shows that wording. For data that must not be recoverable, keep it in the encrypted vault from the start.
- **New note.** Give a name and some text, and it is saved into the notes folder.

### The vault

The encrypted vault needs `age` (`sudo apt install age`). **Unlock vault** asks for a passphrase, and the first time it makes the vault. **Move to vault** encrypts the selected file and removes the original after asking. **Lock vault** closes it, and so does closing the app.

Every path goes through the store's safe-path guard, so a name with `..` in it, an absolute path or a link pointing out is refused before anything is opened, written or deleted.

<!-- image: tab-favourites.png - shared saved items -->
![The Files tab showing the capture catalogue and notes](img/demo/files-captures.webp)
