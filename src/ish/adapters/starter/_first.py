"""Start the command of the arguments, and end: ``python -m`` this module.

``detached.py`` says why the daemon of Windows starts through another process.
"""

import sys

from ish.adapters.starter.detached import DetachedStarter

if __name__ == "__main__":
    DetachedStarter(sys.argv[1:], in_two_steps=False).start()
