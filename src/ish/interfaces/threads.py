"""The count of math threads that a program of ish starts with.

Each program that searches multiplies matrices with the OpenBLAS of
numpy. OpenBLAS starts one thread for each core, and each thread spins
for a while after a product. So 24 threads cost 0.86 s of CPU for one
search of 70,000 chunks, and 4 threads cost 0.06 s, in less time.
"""

import os
import sys
import threading
from collections.abc import Callable, MutableMapping

BLAS_THREADS = "4"
BLAS_VARIABLE = "OPENBLAS_NUM_THREADS"
# A user who sets one of these chose a count, so the cap leaves it alone.
# OpenBLAS reads OPENBLAS_NUM_THREADS, OMP_NUM_THREADS, and
# GOTO_NUM_THREADS. A numpy built on MKL reads MKL_NUM_THREADS, which
# OpenBLAS ignores.
USER_THREAD_VARIABLES = (
    BLAS_VARIABLE,
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "GOTO_NUM_THREADS",
)
# Two threads that cap at once must not see the count of each other.
_LOCK = threading.Lock()


def cap_blas_threads(
    environ: MutableMapping[str, str] | None = None,
    load: Callable[[], object] | None = None,
) -> bool:
    """Load numpy with ``BLAS_THREADS`` threads, unless the user set a count.

    OpenBLAS reads the count once, as numpy loads it. So set the count,
    load numpy, and take the count away again. No child process, such
    as the reader of a PDF, gets it. A count that the user set in any of
    ``USER_THREAD_VARIABLES`` stays, for every process, and numpy loads
    with it. Call this before anything else loads numpy, and only in a
    program that multiplies matrices, because it loads numpy. A thread may
    call it while another does. Once numpy is loaded, the count is fixed,
    so the call changes nothing. Return True when this set the count.
    """
    env = os.environ if environ is None else environ
    with _LOCK:
        if load is None and "numpy" in sys.modules:
            return False
        if any(name in env for name in USER_THREAD_VARIABLES):
            return False
        env[BLAS_VARIABLE] = BLAS_THREADS
        try:
            (load or _load_numpy)()
        finally:
            del env[BLAS_VARIABLE]
    return True


def _load_numpy() -> object:
    """Load numpy, and with it OpenBLAS."""
    import numpy

    return numpy
