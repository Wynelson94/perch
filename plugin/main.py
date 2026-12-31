"""Starts Perch. An older Python has to be able to read this file, so that it can say no."""

import sys

if sys.version_info < (3, 9):  # noqa: UP036
    sys.exit(9)  # bin/perch then tries another one

from perch.cli import main  # noqa: E402

sys.exit(main())
