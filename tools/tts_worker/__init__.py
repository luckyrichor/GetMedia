"""GetMedia Windows TTS worker.

The worker is intentionally self-contained: it only uses the Python standard
library plus the already-installed Applio / audio-separator environment it
launches as subprocesses.  Nothing in this package talks to the public server
outside the private ``/worker/tts`` API.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
