"""Choose the variables that a program passes on to the daemon that it starts.

The daemon outlives the program and works for every other one. The environment of
the program can hold a secret, such as an API key, and options for that program
alone, such as ``ISH_*``. So the daemon gets the names below and no others.

``claude_cli.PASSED_ON`` looks much the same, and has another rule. claude works
for its caller alone, so it also gets a proxy that holds a password.
"""

from collections.abc import Mapping

from ish.domain.address import shown_url

PASSED_ON = frozenset(
    {
        # Find the programs, the user, and the files of the user.
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
        # Reach a tree on a server. The first two lead to a secret and hold none.
        "SSH_AUTH_SOCK",
        "KRB5CCNAME",
        "SVN_SSH",
        "GNUPGHOME",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_NOSYSTEM",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NO_PROXY",
        "no_proxy",
        # Find the models, and use as many threads as the user set.
        "HF_HOME",
        "HF_HUB_CACHE",
        "HF_HUB_OFFLINE",
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "GOTO_NUM_THREADS",
        # What a program of Windows needs to run.
        "SYSTEMROOT",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "PATHEXT",
    }
)

LOCALE = "LC_"
"""The start of each other name of the locale."""

ADDRESSES = frozenset(
    {
        "OLLAMA_HOST",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    }
)
"""The names whose value can hold a user and a password. Such a value stays here."""


def passed_on(environ: Mapping[str, str]) -> dict[str, str]:
    """Return the variables of *environ* that the daemon gets.

    Windows reads a name in any case, and ``os.environ`` gives each one in capitals
    there. So each name of Windows stands in capitals above.
    """
    return {
        name: value
        for name, value in environ.items()
        if name in PASSED_ON
        or name.startswith(LOCALE)
        # An address that shows as it is holds no user, no query, and no fragment.
        or (name in ADDRESSES and shown_url(value) == value)
    }


def kept_back(environ: Mapping[str, str]) -> list[str]:
    """Return each name of ``ADDRESSES`` whose value holds more than an address."""
    return sorted((ADDRESSES & environ.keys()) - passed_on(environ).keys())
