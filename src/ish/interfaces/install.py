"""Set up what works beside ish: the service, a launcher, completion, and editors.

``ish install`` and ``ish uninstall`` go through the targets here. A
target writes only below the home directory of the user, and needs no
rights of an administrator. A second install changes nothing, and
uninstall removes what install wrote and nothing else. The one file it
leaves is the icon that the launchers of every tree share.

A target reads its state from the system, and keeps no record of its
own. The files of the shell and of Neovim come from ``clients/`` beside
this module, which the package ships.
"""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ish import bootstrap, programs
from ish.application.ports.service_manager import ServiceError
from ish.interfaces import daemon_control

CLIENTS = Path(__file__).parent / "clients"

# The shells ish has a completion for.
SHELLS = ("zsh", "bash")

# The Lua modules of the Neovim client. Each loads as ``utils.NAME``.
NVIM_MODULES = (
    "ish.lua",
    "ish_server.lua",
    "ish_link.lua",
    "ish_ask.lua",
    "ish_mark.lua",
    "ish_look.lua",
    "ish_commands.lua",
)

# The file of the Neovim client that Neovim runs at its start. It defines
# the command ``:Ish``, so a person calls no setup function.
NVIM_PLUGIN = "ish.lua"

# The check behind ``:checkhealth ish``. Neovim finds it by this place.
NVIM_HEALTH = Path("lua") / "ish" / "health.lua"

CLIENT_GUIDE = "https://davetothek.github.io/interactive-semantic-hunt/clients/"

# The MCP server of the Claude Code plugin. It reads this tree and the
# server that remote names, so one server brings every tool.
PLUGIN_SERVERS = {"ish": {"command": "ish", "args": ["mcp"]}}

# The servers a person registered by hand whose tools the plugin brings.
BY_HAND = ("ish", "ish-remote")

# The VS Code extension, as the Marketplace names it.
EXTENSION = "davetothek.ish"

# The line an interactive zsh prints its folders of functions after.
FPATH_MARK = "ISH_FPATH:"

Run = Callable[..., subprocess.CompletedProcess]


class InstallError(Exception):
    """Raise when a target cannot be installed or removed. The message says why."""


@dataclass(frozen=True, slots=True)
class State:
    """Whether a target is installed, and whether it is what this ish ships."""

    installed: bool
    detail: str = ""
    current: bool = True
    # Why the system does not use what is installed, when it does not.
    unused: str = ""

    @property
    def settled(self) -> bool:
        """Return True when the target is installed, current, and in use."""
        return self.installed and self.current and not self.unused

    def said(self) -> str:
        """Return the state as a person reads it."""
        if not self.installed:
            return f"not installed, {self.detail}" if self.detail else "not installed"
        words = ["installed"]
        if self.detail:
            words.append(self.detail)
        if not self.current:
            words.append("not current")
        if self.unused:
            words.append(f"but {self.unused}")
        return ", ".join(words)


class Target:
    """One thing ``ish install`` sets up, and ``ish uninstall`` removes."""

    name = ""
    summary = ""

    def state(self) -> State:
        """Return how the target stands. Never raise."""
        raise NotImplementedError

    def steps(self) -> list[str]:
        """Return what an install does, and do nothing."""
        raise NotImplementedError

    def install(self) -> list[str]:
        """Install the target. Return the lines that say what happened."""
        raise NotImplementedError

    def uninstall(self) -> list[str]:
        """Remove the target. Return the lines that say what happened."""
        raise NotImplementedError


def _data_home(environ: Mapping[str, str], home: Path) -> Path:
    """Return the directory where the programs of the user keep their data."""
    return Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")


class Files(Target):
    """A target that is files of the package, copied below the home directory."""

    def pairs(self) -> list[tuple[Path, Path]]:
        """Return each file of the package with the place it goes to.

        Raise ``InstallError`` when this machine has no place for them.
        """
        raise NotImplementedError

    def contents(self) -> list[tuple[Path, bytes]]:
        """Return each place a file goes to, with the bytes the file holds.

        The default is each file of ``pairs``, as the package ships it.
        """
        return [(place, source.read_bytes()) for source, place in self.pairs()]

    def where(self, places: Sequence[Path]) -> Path:
        """Return the folder that the state names for the files at *places*."""
        return places[0].parent

    def root(self) -> Path | None:
        """Return the folder that is the target's own, or None for a shared one.

        Uninstall removes it, and each folder in it, when no file is left.
        """
        return None

    def hints(self) -> list[str]:
        """Return what the person does after an install, when anything."""
        return []

    def state(self) -> State:
        try:
            contents = self.contents()
        except InstallError as exc:
            return State(False, str(exc))
        there = [(place, data) for place, data in contents if place.is_file()]
        if not there:
            return State(False)
        current = len(there) == len(contents) and all(
            place.read_bytes() == data for place, data in there
        )
        return State(True, str(self.where([p for p, _data in contents])), current)

    def steps(self) -> list[str]:
        return [f"write {place}" for place, _data in self.contents()]

    def install(self) -> list[str]:
        lines = []
        for place, data in self.contents():
            try:
                place.parent.mkdir(parents=True, exist_ok=True)
                place.write_bytes(data)
            except OSError as exc:
                raise InstallError(f"Cannot write {place}: {exc}") from exc
            lines.append(f"Wrote {place}")
        return lines + self.hints()

    def uninstall(self) -> list[str]:
        lines = []
        places = [place for place, _data in self.contents()]
        for place in places:
            if not place.is_file():
                continue
            try:
                place.unlink()
            except OSError as exc:
                raise InstallError(f"Cannot remove {place}: {exc}") from exc
            lines.append(f"Removed {place}")
        root = self.root()
        if root is not None:
            for place in places:
                _prune(place.parent, root)
        return lines or [f"{self.name} is not installed."]


def _prune(folder: Path, root: Path) -> None:
    """Remove *folder*, and each folder above it up to *root*, while it is empty."""
    while folder.is_dir() and (folder == root or root in folder.parents):
        if any(folder.iterdir()):
            return
        folder.rmdir()
        folder = folder.parent


class Completion(Files):
    """The shell finishes a filter word on the command line."""

    name = "completion"
    summary = "the shell finishes a filter word, for zsh and bash"

    def __init__(
        self,
        shell: str = "",
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
        run: Run | None = None,
    ) -> None:
        self._environ = os.environ if environ is None else environ
        self._home = home or Path.home()
        self._run = run or programs.run
        self.shell = shell or Path(self._environ.get("SHELL", "")).name

    def reads(self, folder: Path) -> bool | None:
        """Return whether zsh reads *folder* for functions, or None when unknown.

        zsh has no folder of its own for the completions of a user, so a
        file in *folder* does nothing until the config of the person
        names it. Ask an interactive zsh, which reads that config.
        """
        if self.shell != "zsh":
            return None
        script = f'print -r -- "{FPATH_MARK}${{(j.:.)fpath}}"'
        try:
            done = self._run(
                ["zsh", "-ic", script],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        for line in done.stdout.splitlines():
            if line.startswith(FPATH_MARK):
                return str(folder) in line.removeprefix(FPATH_MARK).split(":")
        return None

    def state(self) -> State:
        state = super().state()
        if not state.installed:
            return state
        ((_source, place),) = self.pairs()
        if self.reads(place.parent) is False:
            return State(
                True, state.detail, state.current, "zsh does not read that folder"
            )
        return state

    def pairs(self) -> list[tuple[Path, Path]]:
        data = _data_home(self._environ, self._home)
        if self.shell == "zsh":
            return [(CLIENTS / "shell" / "_ish", data / "zsh/site-functions/_ish")]
        if self.shell == "bash":
            place = data / "bash-completion" / "completions" / "ish"
            return [(CLIENTS / "shell" / "ish.bash", place)]
        named = f"the shell {self.shell}" if self.shell else "this shell"
        raise InstallError(
            f"ish has no completion for {named}. Name one of "
            f"{' and '.join(SHELLS)}: --shell zsh"
        )

    def hints(self) -> list[str]:
        ((_source, place),) = self.pairs()
        if self.shell == "zsh":
            reads = self.reads(place.parent)
            if reads:
                return ["zsh reads that folder. Open a new shell."]
            line = f"  fpath=({place.parent} $fpath)"
            if reads is False:
                return [
                    "zsh does not read that folder. Add this line to ~/.zshrc, "
                    "before compinit, and open a new shell:",
                    line,
                ]
            return [
                "zsh must read that folder. Add this line to ~/.zshrc, "
                "before compinit, when it does not:",
                line,
            ]
        return [
            "bash-completion reads that folder. Without bash-completion, "
            "add this line to ~/.bashrc:",
            f"  source {place}",
        ]


class Nvim(Files):
    """The Neovim client: the picker, the server, links, and questions."""

    name = "nvim"
    summary = "the Neovim client: an fzf-lua picker, links, and questions"

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
        platform: str = sys.platform,
    ) -> None:
        self._environ = os.environ if environ is None else environ
        self._home = home or Path.home()
        self._platform = platform

    def _directories(self) -> tuple[Path, Path]:
        """Return the data directory and the config directory of Neovim."""
        app = self._environ.get("NVIM_APPNAME") or "nvim"
        if self._platform == "win32":
            local = Path(
                self._environ.get("LOCALAPPDATA") or self._home / "AppData" / "Local"
            )
            return local / f"{app}-data", local / app
        config = Path(self._environ.get("XDG_CONFIG_HOME") or self._home / ".config")
        return _data_home(self._environ, self._home) / app, config / app

    def pairs(self) -> list[tuple[Path, Path]]:
        data, _config = self._directories()
        # A package that Neovim loads at its start, with no plugin manager.
        package = data / "site" / "pack" / "ish" / "start" / "ish"
        pairs = [
            (CLIENTS / "nvim" / name, package / "lua" / "utils" / name)
            for name in NVIM_MODULES
        ]
        by_place = (NVIM_HEALTH, Path("plugin") / NVIM_PLUGIN)
        return pairs + [(CLIENTS / "nvim" / name, package / name) for name in by_place]

    def uninstall(self) -> list[str]:
        """Remove the package. One line names the two files found by their place."""
        lines = super().uninstall()
        by_place = [str(place) for _source, place in self.pairs()[len(NVIM_MODULES) :]]
        if not all(f"Removed {place}" in lines for place in by_place):
            return lines
        return [*lines[: -len(by_place)], f"Removed {' and '.join(by_place)}"]

    def hints(self) -> list[str]:
        lines = [
            "Neovim loads the client at its next start and defines :Ish. "
            "Map the <Plug> names in your config, for example:",
            "  vim.keymap.set('n', '<leader>fi', '<Plug>(ish-search)')",
            "  vim.keymap.set({'n', 'x'}, '<leader>fa', '<Plug>(ish-ask)')",
            "The Lua functions work too:",
            "  vim.keymap.set('n', '<leader>fi', function() "
            "require('utils.ish').search() end)",
            "  vim.keymap.set('n', '<leader>fa', function() "
            "require('utils.ish_ask').ask() end)",
            f"The picker needs fzf-lua. See {CLIENT_GUIDE}",
        ]
        _data, config = self._directories()
        own = config / "lua" / "utils" / "ish.lua"
        if own.is_file():
            lines.append(
                f"{own} is a copy of your own, which Neovim loads first. "
                "Remove it to use this one."
            )
        return lines

    def root(self) -> Path:
        data, _config = self._directories()
        return data / "site" / "pack" / "ish"

    def where(self, places: Sequence[Path]) -> Path:
        return self.root() / "start" / "ish"


class Service(Target):
    """ish daemon as a service of the user, which keeps ``watch_trees`` current."""

    name = "service"
    summary = "ish daemon as a service of the user, which starts at login"

    def __init__(
        self,
        manager: Any = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._given = manager
        self._environ = os.environ if environ is None else environ

    def _manager(self) -> Any:
        return self._given or bootstrap.build_service_manager()

    def state(self) -> State:
        try:
            state = self._manager().state()
        except Exception as exc:
            return State(False, f"cannot read the service: {exc}")
        if not state.installed:
            return State(False)
        if not state.enabled:
            return State(True, "does not start at login", current=False)
        return State(True, "running" if state.running else "stopped")

    def steps(self) -> list[str]:
        return [
            "install the service, and start it now and at each login: "
            + " ".join(bootstrap.daemon_command())
        ]

    def install(self) -> list[str]:
        manager = self._manager()
        other = daemon_control.other_daemon_runs()
        try:
            manager.install(self._environ.get("PATH", ""))
        except ServiceError as exc:
            raise InstallError(str(exc)) from exc
        lines = ["Installed. The service starts now, and at each login."]
        if other:
            # The service finds that daemon and ends at once with success, so systemd
            # starts it no more before the next login.
            try:
                daemon_control.restart_daemon(lines.append)
            except daemon_control.FAILURES as exc:
                lines.append(
                    "The ish daemon that ran did not change to the service. "
                    f"{daemon_control.reason_of(exc)} "
                    "To try again, run: ish daemon restart"
                )
        return lines

    def uninstall(self) -> list[str]:
        try:
            self._manager().uninstall()
        except ServiceError as exc:
            raise InstallError(str(exc)) from exc
        return ["Removed the service."]


class Launcher(Target):
    """A launcher of the window of one tree, in the application menu."""

    name = "launcher"
    summary = "a launcher of the window of a tree, in the application menu"

    def __init__(
        self,
        tree: Path,
        placed: Callable[[Path], Path] | None = None,
        make: Callable[[Path], Path] | None = None,
    ) -> None:
        self._tree = tree
        self._placed = placed
        self._make = make

    def _place(self) -> Path:
        if self._placed is not None:
            return self._placed(self._tree)
        from ish.interfaces import launcher

        return launcher.placed(self._tree)

    def state(self) -> State:
        place = self._place()
        if not place.exists():
            return State(False, f"for {self._tree}")
        return State(True, str(place))

    def steps(self) -> list[str]:
        return [f"write {self._place()}"]

    def install(self) -> list[str]:
        from ish.interfaces import launcher

        if not self._tree.is_dir():
            raise InstallError(f"{self._tree} is no directory.")
        try:
            written = (self._make or launcher.install_for)(self._tree)
        except launcher.LauncherError as exc:
            raise InstallError(str(exc)) from exc
        return [f"Wrote {written}"]

    def uninstall(self) -> list[str]:
        place = self._place()
        if not place.exists():
            return [f"{self.name} is not installed."]
        try:
            # The launcher of macOS is a folder.
            if place.is_dir():
                shutil.rmtree(place)
            else:
                place.unlink()
        except OSError as exc:
            raise InstallError(f"Cannot remove {place}: {exc}") from exc
        return [f"Removed {place}"]


class Claude(Files):
    """The Claude Code plugin: the tools of ish, and two skills that use them.

    Claude Code loads a plugin from a folder of its skills directory, so
    the plugin is a copy of files, as the Neovim client is. Its MCP
    config names one server, ``ish mcp``, which reads this tree and the
    server that ``remote`` names.
    """

    name = "claude"
    summary = "the Claude Code plugin: the ish tools, and skills to find and to answer"

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> None:
        self._environ = os.environ if environ is None else environ
        self._home = home or Path.home()

    def root(self) -> Path:
        named = self._environ.get("CLAUDE_CONFIG_DIR")
        return Path(named or self._home / ".claude") / "skills" / "ish"

    def where(self, places: Sequence[Path]) -> Path:
        return self.root()

    def pairs(self) -> list[tuple[Path, Path]]:
        shipped = CLIENTS / "claude"
        files = sorted(path for path in shipped.rglob("*") if path.is_file())
        return [(path, self.root() / path.relative_to(shipped)) for path in files]

    def contents(self) -> list[tuple[Path, bytes]]:
        config = json.dumps({"mcpServers": PLUGIN_SERVERS}, indent=2) + "\n"
        return [*super().contents(), (self.root() / ".mcp.json", config.encode())]

    def _by_hand(self) -> list[str]:
        """Return the servers of the plugin that the person registered by hand."""
        named = self._environ.get("CLAUDE_CONFIG_DIR")
        file = Path(named) / ".claude.json" if named else self._home / ".claude.json"
        try:
            registered = json.loads(file.read_text(encoding="utf-8"))["mcpServers"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        if not isinstance(registered, dict):
            return []
        return [name for name in BY_HAND if name in registered]

    def hints(self) -> list[str]:
        lines = [
            "Claude Code loads the plugin at its next session, as ish@skills-dir. "
            "In a session that runs, type /reload-plugins.",
        ]
        for name in self._by_hand():
            lines += [
                f"You registered the MCP server {name} by hand, and the plugin "
                "brings its tools too. Remove yours:",
                f"  claude mcp remove {name} -s user",
            ]
        return lines


class Vscode(Target):
    """The VS Code extension, from the Marketplace."""

    name = "vscode"
    summary = "the VS Code extension, from the Marketplace"

    def __init__(
        self,
        which: Callable[[str], str | None] | None = None,
        run: Run | None = None,
    ) -> None:
        self._which = which or programs.find
        self._run = run or programs.run

    def _code(self, *arguments: str, seconds: int) -> str:
        """Run the ``code`` command of VS Code, and return what it printed."""
        code = self._which("code")
        if code is None:
            raise InstallError(
                "The code command of VS Code is not on the PATH. In VS Code, "
                "run: Shell Command: Install 'code' command in PATH"
            )
        words = [code, *arguments]
        try:
            done = self._run(
                words, capture_output=True, text=True, check=False, timeout=seconds
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallError(f"Cannot run {' '.join(words)}: {exc}") from exc
        if done.returncode != 0:
            said = (done.stderr or done.stdout).strip()
            raise InstallError(f"{' '.join(words)} failed: {said}")
        return done.stdout

    def _version(self) -> str | None:
        """Return the version of the extension in VS Code, or None when it has none."""
        listed = self._code("--list-extensions", "--show-versions", seconds=30)
        for line in listed.splitlines():
            name, _at, version = line.strip().partition("@")
            if name.lower() == EXTENSION:
                return version
        return None

    def state(self) -> State:
        if self._which("code") is None:
            return State(False, "the code command of VS Code is not on the PATH")
        try:
            version = self._version()
        except InstallError as exc:
            return State(False, str(exc))
        return State(True, f"version {version}") if version else State(False)

    def steps(self) -> list[str]:
        return [f"run: code --install-extension {EXTENSION} --force"]

    def install(self) -> list[str]:
        # With --force, VS Code takes the newest version over an older one.
        self._code("--install-extension", EXTENSION, "--force", seconds=180)
        lines = [f"Installed {EXTENSION} {self._version() or ''}".rstrip() + "."]
        server = self._which("ish-mcp")
        if server:
            lines += [
                "The extension starts ish-mcp. When VS Code cannot find it, set "
                "ish.command in the settings of VS Code:",
                f"  {server}",
            ]
        return lines

    def uninstall(self) -> list[str]:
        if self._version() is None:
            return [f"{self.name} is not installed."]
        self._code("--uninstall-extension", EXTENSION, seconds=60)
        return [f"Removed {EXTENSION} from VS Code."]


def targets(tree: Path, shell: str = "") -> dict[str, Target]:
    """Return every target by its name, in the order a person reads them.

    *tree* is the tree of the launcher, and *shell* the shell of the
    completion, or nothing for the shell of the user.
    """
    found: list[Target] = [
        Service(),
        Launcher(tree),
        Completion(shell),
        Nvim(),
        Vscode(),
        Claude(),
    ]
    return {target.name: target for target in found}
