"""``python -m ragrock``: same as the ``ragrock`` command."""

import sys

from .cli import main

sys.exit(main())
