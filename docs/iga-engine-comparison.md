# IGA engine comparison on the uConsole

I ran three alternating trials on the CM5 uConsole using the same loopback
fixture. First-frame time is the median time from launch until the fixture’s
first animation-frame callback. Memory is the median readable process-tree
proportional set size, covering each browser and the child processes that
could be read.

| Engine | First frame, one page | Memory, one page | Memory, three pages |
| --- | ---: | ---: | ---: |
| IGA with Qt WebEngine | 388 ms | 203,994 KiB | 242,499 KiB |
| System Chromium | 644 ms | 333,151 KiB | 379,892 KiB |

The observed Debian package totals were 175,321 KiB for Qt WebEngine core and
the PyQt bindings and 338,049 KiB for Chromium and Chromium Common, excluding
other dependencies. Chromium ran headless and IGA used the Qt offscreen
desktop launcher. Both retained sandboxing. These numbers describe this
fixture and those launch modes.

The official CEF build index lists Linux ARM64 and ARM32 distributions, as
well as Windows x64 and both macOS architectures. The selected Linux ARM64
CEF 150 client is a 397,576,562-byte download. That is an archive size, while
the Debian figures above are installed package sizes. A Linux ARM build
listing alone does not establish Pi Zero 2 W compatibility or performance.
[Official CEF build index](https://cef-builds.spotifycdn.com/index.html).

## How AIO uses IGA

AIO embeds the shared widget from the [IGA Browser repository](https://github.com/AceMedia/iga-browser).
The pinned source is in [vendor/iga](../vendor/iga), and the AIO adapter
supplies the tab styling, settings and profile lock. IGA owns the browser
logic, including its Qt WebEngine backend. Browser changes start there.
The AIO installer and Debian package carry the pin for offline use.

## Earlier real-page measurements

The earlier uConsole run used Wikipedia, example.com and debian.org and
sampled memory eight seconds after load. It reported 350 MB for one page
and 380 MB for three in Qt WebEngine, and 549 MB and 592 MB in Chromium
app mode. Chromium reported 0.8 seconds to load against 1.4 seconds for Qt.
Those observations complement the loopback fixture below. The pages,
warm-up interval and load milestone differ, so the figures should be read
as two separate experiments. [Earlier benchmark on #110](https://github.com/AceMedia/aiov2_ctl/issues/110#issuecomment-7243691424).

## CM5 comparison on a shared graphical display

Three trials per engine ran on the same private Xvfb display. Each loaded the
same loopback fixture using a fresh profile. Qt WebEngine used the IGA window,
Chromium used app mode, and CEF used the official ARM64 CefSimple sample.
The tests kept browser sandboxing enabled. The CEF archive matched the hash
published by the build index and occupied about 2.3 GiB after extraction.

| Engine | Median first frame, one page | Median PSS, one page | Median PSS, three pages |
| --- | ---: | ---: | ---: |
| IGA with Qt WebEngine | 836 ms | 354,308 KiB | 409,294 KiB |
| System Chromium | 612 ms | 352,975 KiB | 361,493 KiB |
| CEF with CefSimple | 569 ms | 348,824 KiB | 348,097 KiB |

The similar one-page memory figures and the reversed launch-time ranking
show that the launch mode matters. The CEF result is for the sample shell.
The three-page run verified all three documents kept responding before
sampling PSS. IGA opened two extra tabs through its launcher. Chromium and
CefSimple opened two extra windows from the fixture. The routes share the
display and workload but have different window and process models. The
three-page CefSimple median is within the one-page variation, so the
samples cannot establish the incremental memory cost of a CEF page.
The two reachable test devices report Raspberry Pi 5 Model B and Compute
Module 5 Lite. Neither represents a Pi 4 or Pi Zero 2 W. As a rough capacity
check, the measured three-page browser trees alone use 68% to 78% of the
nominal 512 MiB available on a Zero 2 W, before the OS, desktop or AIO.
This makes sustained three-page use a poor assumption. A Pi 4 with 2 GiB
would have substantially more memory headroom, but startup time and
graphics performance are still unmeasured on both devices.

IGA is the shared browser for AIO, with Qt WebEngine as its current backend.
The existing Qt integration and Debian packaging support that choice, and
the same browser builds for Windows and macOS. System Chromium is a reasonable standalone Linux
option. On this fixture CefSimple started quickest by the median, but that
alone does not justify shipping and maintaining its own browser runtime.
The lower-end Pi estimates are capacity guidance for the current browser.

### Raw shared-display samples

Each cell shows the three first-frame times or PSS readings, in trial order.
First-frame readings are from the one-page run.

| Engine | First frame in ms | One-page PSS in KiB | Three-page PSS in KiB |
| --- | --- | --- | --- |
| Qt WebEngine | 903, 815, 836 | 354308, 355996, 353663 | 407899, 409294, 411765 |
| Chromium | 617, 579, 612 | 356753, 352975, 352935 | 361493, 361170, 361902 |
| CefSimple | 971, 535, 569 | 348311, 348824, 348978 | 361082, 347451, 348097 |
