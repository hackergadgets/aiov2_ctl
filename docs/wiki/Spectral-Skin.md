# Spectral Skin

Settings > Display lets you change how the app looks without changing what it does. Every tab, ability and reading stays exactly where it was; only the styling changes.

## The two skins

- **Pixel** is the app's own look, the default.
- **Spectral** offers three looks: **Orbiter**, **Cyber** and **Terminal**. They use glass panels with small rounded corners, amber focus rings, status chips and rows with the name in small capitals and the value on the right. Orbiter is the warm amber look, Cyber is a flatter neon look, and Terminal is a green-on-black console look. Orbiter also draws amber HUD corner brackets on cards and a still starfield behind the window, using a cached background. High contrast suppresses these effects.

Pick one and the whole app redraws at once. No restart.


## What changes and what stays

- **Changes:** colours, panel shapes, focus rings, chips and fonts (the Spectral looks ask for DejaVu Sans and DejaVu Sans Mono, which ship with Raspberry Pi OS, with free fallbacks).
- **Stays:** our tabs stay at the top where they always are, and every tab, button, setting and reading keeps its place and its behaviour. The skin is paint, nothing more.

## Depth controls

I added a **Depth controls** switch under Settings > General > Display. Switch it on to give each of the four looks raised, three-dimensional keys and recessed input fields in its own colours. The keys respond visually as you press them. Switch it off for the flat controls.

<!-- image: depth-controls.png - raised keys and recessed fields in the selected skin -->
<!-- image: orbiter-hud.png - the Orbiter starfield and HUD corners -->

## Fonts

Spectral ships no font files of its own. It names DejaVu Sans Mono and DejaVu Sans, which are free under the Bitstream Vera licence and already installed on Raspberry Pi OS, so Spectral mode asks for the same with free fallbacks.

## Credit

The Orbiter, Cyber and Terminal looks are the design of Stephen Paul of Spectral ([github.com/stephenbuildsstuff/spectral](https://github.com/stephenbuildsstuff/spectral)), used here with his blessing under the MIT licence. The names, colours and type scale are his; our code only turns them into the app's own styling so the tabs and abilities carry on unchanged.

See also [GUI](GUI) and [Ops App](Ops-App).

<!-- image: spectral-orbiter.png - the Orbiter look -->
<!-- image: spectral-cyber.png - the Cyber look -->
![The Home tab in the green on black Terminal look](img/demo/spectral-terminal-home.webp)
