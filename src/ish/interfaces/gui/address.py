"""Where the server of ``ish gui`` listens, and the line that says so.

The host and the form of the address live here alone, because the server,
its guard, and the line on the terminal must name the same address.
"""

import asyncio
import os
import socket
import sys
from collections.abc import Awaitable, Callable

# The loopback address, which no other machine reaches.
HOST = "127.0.0.1"

# The seconds between two looks at a server that does not listen yet.
POLL_SECONDS = 0.02


def address(port: int, host: str = HOST) -> str:
    """Return the address of a window on *port*, under the name *host*."""
    return f"http://{host}:{port}"


def refusal(port: int) -> str:
    """Return why no server can listen on *port*, or nothing when one can.

    Bind the way the server of asyncio does. On POSIX that passes over the
    connections of a server that ended, so the next window can take the
    same port at once. On Windows the same option takes a port that
    another program holds, so leave it off there.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, os.name == "posix")
        try:
            probe.bind((HOST, port))
        except OSError as exc:
            return exc.strerror or str(exc)
    return ""


async def announce(
    port: int,
    listens: Callable[[], bool],
    pause: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> None:
    """Write the address of the window on stderr once *listens* returns True.

    The hooks of a start run before the server listens, and an address that
    does not answer yet helps nobody. ``print`` writes nothing where a
    program of Windows has no console.
    """
    while not listens():
        await pause(POLL_SECONDS)
    print(
        f"The window is at {address(port)}. Press ctrl+c to stop it.",
        file=sys.stderr,
        flush=True,
    )
