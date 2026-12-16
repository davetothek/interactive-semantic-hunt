"""Run the git guard of ``_guard_git`` as the PreToolUse hook on Bash.

Python compiles a script on each run, and keeps the bytecode of an
imported module in ``__pycache__``. This hook runs on each Bash command,
so the rules live in a module and this script only imports it. When
Python cannot write the cache, it compiles the module and goes on.
"""

import sys

from _guard_git import main

if __name__ == "__main__":
    sys.exit(main())
