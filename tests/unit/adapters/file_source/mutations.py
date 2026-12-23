"""Damage an answer of a server in many ways, the same on every run."""

import random
from collections.abc import Iterator


def mutations(whole: bytes, count: int) -> Iterator[bytes]:
    """Yield each start of *whole*, then *count* damaged copies of it.

    Take at most 1000 starts, evenly over a long answer. A damaged copy
    has one to three faults: a changed byte, bytes left out, bytes twice,
    or bytes of no meaning.
    """
    step = len(whole) // 1000 + 1
    for end in range(0, len(whole), step):
        yield whole[:end]
    chosen = random.Random(whole)
    for _ in range(count):
        damaged = bytearray(whole)
        for _fault in range(chosen.randint(1, 3)):
            start = chosen.randrange(len(damaged) + 1)
            end = start + chosen.randint(1, 8)
            damaged[start:end] = chosen.choice(
                (
                    b"",
                    damaged[start:end] * 2,
                    chosen.randbytes(end - start),
                    bytes(end - start),
                    chosen.choice(b"0123456789abcdef-_ /.\n").to_bytes(),
                )
            )
        yield bytes(damaged)
