"""For pytest: what tests/run.py does before any check runs."""

import os
import tempfile

os.environ["CLAUDE_CONFIG_DIR"] = tempfile.mkdtemp()  # call_claude never reads your own settings.json here
