"""Channels between the programs of one user and the ish daemon.

``unix.py`` is the channel over a Unix socket, for Linux and macOS, and
``pipe.py`` the one over a named pipe, for Windows. Each channel shares
``_daemon_lock.py``, the lock that lets one daemon open a doorway,
``_daemon_file.py``, where a program finds the daemon, ``_parts.py``, a
file that is not whole yet, and ``_errors.py``, an error of the system as
an error of the port.
"""
