"""The parts of the rules of ``interfaces/editing.py``, one job in each module.

``text`` reads characters, lines, and words. ``motions`` and ``objects`` are
the tables of what a key means as a place or a span. ``operators`` takes a
span, whatever key gave it. ``edits`` holds the keys with no motion. ``state``
holds what the field keeps between two keys, and ``keys`` says which keys
make a whole command. ``editing.py`` runs a command.
"""
