"""Settings > Accessibility > Squelch: add, try, switch and remove your own MCP servers. The list is in ops_agent.mcp_links."""
import importlib.util

from ops_agent import mcp_links

ADD = "\0add"
WARNING = ("Claude and Codex can then use it when you ask Squelch about it. What it answers goes to the company behind that "
           "assistant. You are asked on this screen before anything there is changed.")


def summary(at=None):
    links, why = mcp_links.load(at)
    if why:
        return why
    on = [link.shown for link in links if link.on]
    return f"In use: {', '.join(on)}." if on else "None in use." if links else "None added."


def try_it(link):
    """(works, a sentence). Off the GUI thread: it can take half a minute."""
    spec = importlib.util.spec_from_file_location("aio_mcp_link", mcp_links.GATE)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate.check(link)


def test(win, link, then=lambda ok: None):
    from . import dialogs, media
    win.say(f"Trying {link.shown}...")

    def done(got):
        ok, text = (False, "It could not be tried.") if isinstance(got, Exception) else got
        if getattr(win, "_closing", False):
            return
        dialogs.info(win, text, link.shown)
        then(ok)
    media.in_background(lambda: try_it(link), done)


def add(win, refresh):
    from . import dialogs
    name = dialogs.prompt(win, "A short name, as you would say it to Squelch.", "Add an MCP server", ok="Next")
    if not name:
        return
    target = dialogs.prompt(win, "Its web address, starting with https://, or a command that runs it, such as:\n"
                                 "ssh me@example.com mcp", name, ok="Next")
    if not target:
        return
    token = ""
    if "://" in target:
        token = dialogs.secret(win, "Its key, if it needs one. It is kept in a file only you can read.", name, ok="Next")
        if token is None:
            return
    try:
        link = mcp_links.from_form(name, target, token)
        if not dialogs.confirm(win, f"Add {link.shown} at {link.where()}?\n\n{WARNING}", "Add an MCP server", yes="Add", no="Cancel"):
            return
        mcp_links.added(link)
    except (mcp_links.LinkError, OSError) as exc:
        dialogs.info(win, str(exc) if isinstance(exc, mcp_links.LinkError) else "It could not be saved.", "Not added")
        return
    refresh()
    test(win, link)


def one(win, link, refresh):
    from . import dialogs
    picked = dialogs.menu(win, [("Try it", "try"), ("Turn off" if link.on else "Turn on", "switch"),
                                ("Ask me only before a change" if link.ask else "Ask me every time", "ask"), ("Remove", "remove")],
                          link.shown, f"{link.where()}\n{'In use' if link.on else 'Off'}", cancel="Back")
    try:
        if picked == "try":
            test(win, link)
        elif picked == "switch":
            mcp_links.switched(link.name, not link.on)
        elif picked == "ask":
            mcp_links.changed(link.name, ask=not link.ask)
        elif picked == "remove" and dialogs.confirm(win, f"Remove {link.shown}? Its address and any key are deleted from this "
                                                         "uConsole.", "Remove an MCP server", yes="Remove"):
            mcp_links.removed(link.name)
    except (mcp_links.LinkError, OSError) as exc:
        dialogs.info(win, str(exc) if isinstance(exc, mcp_links.LinkError) else "It could not be saved.", "Not changed")
    refresh()


def manage(win, refresh):
    from . import dialogs
    links, why = mcp_links.load()
    if why:
        dialogs.info(win, why, "Your own MCP servers")
        return
    options = [(f"{link.shown}\n{'In use' if link.on else 'Off'}, {link.where()}", link.name) for link in links]
    if len(links) < mcp_links.MOST:
        options.append(("Add a server", ADD))
    picked = dialogs.menu(win, options, "Your own MCP servers", "Tools of your own that Claude and Codex may use through Squelch.",
                          cancel="Close")
    if picked == ADD:
        add(win, refresh)
    elif picked is not None:
        one(win, next(link for link in links if link.name == picked), refresh)
