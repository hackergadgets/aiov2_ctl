import sys

if sys.argv[1:2] == ["--iga"]:
    from .iga_window import main
    sys.exit(main(sys.argv[2:]))

from . import launchers

code = launchers.command(sys.argv[1:])
if code is not None:
    sys.exit(code)

from .app import main

sys.exit(main())
