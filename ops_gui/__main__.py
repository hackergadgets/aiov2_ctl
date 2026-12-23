import sys

USAGE = """usage: uconsole-ops [--tab NAME] [--iga [ADDRESS]] [--install-launchers [--only app|console]] [--remove-launchers]

Open the uConsole Ops window (the same as: python3 -m ops_gui).

  --tab NAME            open on that tab
  --iga [ADDRESS]       open the IGA browser window on its own
  --install-launchers   write the start-menu entries for this user
  --remove-launchers    remove them again
"""


def main(argv=None):
    """The window, or one of the small jobs above. Also the uconsole-ops command a pip install makes."""
    from ops_agent.system_path import add_system_folders

    add_system_folders()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["--help"], ["-h"]):
        print(USAGE, end="")
        return 0
    if argv[:1] == ["--iga"]:
        from .iga_window import main as iga_main
        return iga_main(argv[1:])

    from . import launchers

    code = launchers.command(argv)
    if code is not None:
        return code

    from .app import main as app_main

    return app_main()


if __name__ == "__main__":
    sys.exit(main())
