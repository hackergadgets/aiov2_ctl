"""The kit test's steps for the Together tab (#557). They drive the real page and only read: two fixed cities are
looked up, never the owner's place or position. Nothing is played, opened or sent, and what was open comes back."""
from ops_agent import together

TAB = "Together"
CITIES = ({"key": "city:2643743", "label": "London"}, {"key": "city:2638077", "label": "Sheffield"})
OFF = "The Together tab is off. Add it in Settings > Features"


def is_on(win):
    return TAB in getattr(win, "names", ())


def page_of(overlay):
    """The page, with the owner's own place put aside, or None while it is still being made."""
    page = overlay.win.pages.get(TAB)
    if page is None or not hasattr(page, "visit"):
        return None
    page.visit()
    return page


def put_back(win):
    page = getattr(win, "pages", {}).get(TAB)
    if hasattr(page, "leave"):
        page.leave()


def trouble(page):
    """What went wrong with the last request, from the page's own note, or None while it is still asking."""
    note = page.note.text()
    if not note or note.endswith("..."):
        return None
    if note == together.UNREACHABLE:
        return "skip", "Together could not be reached from here"
    return "skip" if note.startswith(together.PAUSE) else "fail", note


def _asked(overlay, begin):
    """Start the request once. The page, or None when there is nothing to look at yet."""
    page = page_of(overlay)
    if page is None:
        return None
    if not overlay.demo:
        overlay.demo["at"] = overlay.clock()
        begin(page)
        return None
    return page


def _took(overlay):
    return f"in {max(0.1, overlay.clock() - overlay.demo['at']):.1f} s"


def look_place(overlay):
    def begin(page):
        page.card = None                                # visit() has the owner's own, so only a fresh answer counts
        page.open_place(CITIES[0])
    page = _asked(overlay, begin)
    if page is None:
        return None
    if page.card is not None and page.card.key == CITIES[0]["key"]:
        return "pass", f"a place opened {_took(overlay)}"
    return trouble(page)


def look_compare(overlay):
    page = page_of(overlay)
    if page is not None and page.card is None:
        return "skip", "there is no open place to compare with"

    def begin(page):
        page.other = None
        page.compare_with(CITIES[1])
    page = _asked(overlay, begin)
    if page is None:
        return None
    if page.other is not None and page.other.key != page.card.key:
        return "pass", f"two places compared {_took(overlay)}"
    return trouble(page)


def look_world(overlay):
    def begin(page):
        page.world.clear()
        already = page.section == "world"
        page.show_section("world")                      # asks by itself when it was not the page on show
        if already:
            page.fetch_world()
    page = _asked(overlay, begin)
    if page is None:
        return None
    if page.world.count():
        return "pass", f"{page.world.count()} world moments arrived"
    found = trouble(page)
    return ("pass", "it answered, and nothing has happened in the last two hours") if found and found[1] == page.QUIET else found


def look_listen(overlay):
    """The radio stations, then the receivers. Neither is contacted."""
    page = page_of(overlay)
    if page is None:
        return None
    if page.card is None:
        return "skip", "there is no open place to look near"
    demo = overlay.demo

    def ask(name):
        page.list.clear()
        page.fetch_list(name)
    if not demo:
        demo["asking"] = "radio"
        page.show_section("listen")
        ask("radio")
        return None
    if not page.list.count():
        return trouble(page)
    demo[demo["asking"]] = page.list.count()
    if demo["asking"] == "radio":
        demo["asking"] = "receivers"
        ask("receivers")
        return None
    return "pass", f"{demo['radio']} stations and {demo['receivers']} receivers listed. None was contacted"


def _view(page, section):
    return page.views[[key for key, _, _ in page.VIEWS].index(section)]


def look_nearby(overlay):
    page = page_of(overlay)
    if page is None:
        return None
    if page.section != "nearby":
        page.show_section("nearby")
    near = _view(page, "nearby")
    lists = near.lists()
    if lists is None:
        return ("fail", near.places.error) if near.places.error else None
    near.query.setText(CITIES[1]["label"])
    near.search()
    if not near.list.count() or lists.nearest(51.5, -0.12) is None:
        return "fail", "the list of places found nothing"
    return "pass", "places were found with no network" + (", towns and villages too" if lists.towns is not None else "")


def drawn(widget):
    """Whether the view holds a real picture: a blank one has a single colour or two."""
    image = widget.grab().toImage()
    if image.width() < 40 or image.height() < 40:
        return False
    return len({image.pixel(x, y) for x in range(0, image.width(), 7) for y in range(0, image.height(), 7)}) >= 4


def _look_drawn(section, words):
    def look(overlay):
        page = page_of(overlay)
        if page is None:
            return None
        if page.section != section:
            page.show_section(section)
            return None                                 # let it have its size first
        return ("pass", words) if drawn(_view(page, section).view) else None
    return look


def look_signals(overlay):
    page = page_of(overlay)
    if page is None:
        return None
    page.show_section("signals")
    if page.is_sending():
        return "pass", "sending is on, as you left it. This test sent nothing"
    return "pass", "sending is off, and this test sent nothing"


def checks(Check):
    """The steps, made with the kit test's own Check."""
    def step(key, title, text, look, **more):
        return Check("together-" + key, "Together: " + title, text, look=look, tab=TAB, **more)
    return (
        step("place", "a place", "Place looks up a town or city: its time, daylight, weather and more. This opens "
             "London, not your own position.", look_place),
        step("compare", "compare", "Compare puts two places side by side, with the hours that suit both.", look_compare),
        step("world", "world", "World lists sunrises, sunsets and weather from the last two hours.", look_world),
        step("listen", "listen", "Listen finds radio stations and shortwave receivers near a place. This only asks for "
             "the lists.", look_listen, seconds=8),
        step("nearby", "nearby", "Nearby finds the nearest town with no network. The list is on this uConsole.",
             look_nearby),
        step("sky", "night sky", "The stars and constellations over a place, worked out here with no network.",
             _look_drawn("sky", "the sky was drawn")),
        step("globe", "globe", "The world with day and night as they are now.", _look_drawn("globe", "the globe was drawn")),
        step("signals", "signals", "Signals can share counts of what this uConsole hears, only after you press Start "
             "sending. This only opens the page.", look_signals),
    )
