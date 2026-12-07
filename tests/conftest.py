import os
import tempfile

# Isolate every test run: fresh data dir, offline backend, no approvals prompts unless a test asks.
_tmp = tempfile.mkdtemp(prefix="seek-test-")
os.environ["SEEK_DATA_DIR"] = _tmp
os.environ["SEEK_BACKEND"] = "offline"
os.environ.setdefault("SEEK_CHROMIUM_PATH", "/opt/pw-browsers/chromium")

import pytest  # noqa: E402

from seek.config import settings  # noqa: E402


@pytest.fixture(autouse=True)
def _auto_approve():
    settings.update({"approvals": {"mode": "auto"}, "backend": "offline"})
    yield
