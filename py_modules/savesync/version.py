"""Version constants.

``VERSION`` is the human-facing release version. ``PROTOCOL_VERSION`` is bumped
only when the wire format changes in a way that is not backwards compatible;
peers refuse to sync across a mismatch rather than risk corrupting saves.
"""

VERSION = "0.1.1"
PROTOCOL_VERSION = 1
