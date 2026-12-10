"""Keep module-level logs, indexes and journals away from real app data on import."""
import os
import tempfile

_state = tempfile.TemporaryDirectory(prefix="trains-pytest-", ignore_cleanup_errors=True)
os.environ["TRAINS_DATA_DIR"] = _state.name
