"""`python -I -m brain_briefing …` (systemd): -I bỏ PYTHONPATH/PYTHONSTARTUP/thư mục hiện tại."""

import sys

from .main import main

sys.exit(main())
