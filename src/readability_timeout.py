"""
Put a time limit on readabilipy's Node subprocess.

readabilipy runs Mozilla Readability in a Node subprocess with no timeout, so
a page that makes Readability spin hangs the whole agent run. Importing this
module makes that subprocess time out, which raises subprocess.TimeoutExpired.
Callers already fall back to plain markdown conversion when readabilipy fails.
"""

import subprocess
from types import SimpleNamespace

import readabilipy.simple_json

READABILITY_TIMEOUT_SECONDS = 60


def _run_with_timeout(*args, **kwargs):
    kwargs.setdefault("timeout", READABILITY_TIMEOUT_SECONDS)
    check = kwargs.pop("check", False)  # subprocess.run's own default
    return subprocess.run(*args, check=check, **kwargs)


# Replace only readabilipy's reference to the subprocess module, so nothing else changes
readabilipy.simple_json.subprocess = SimpleNamespace(  # type: ignore[attr-defined]
    run=_run_with_timeout,
    PIPE=subprocess.PIPE,
    CalledProcessError=subprocess.CalledProcessError,
)
