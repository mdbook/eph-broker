"""errors.py: exceptions the client modules share.

Kept out of agentdir.py because that file runs as __main__ under `python3 -m`: importing a class back from it
loads the file a second time, and an `except` on that second class never matches (ticket 4750).
"""


class APIError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
