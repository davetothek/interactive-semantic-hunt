"""Test the targets of ish install: what each writes, reads, and removes."""

import json
import subprocess
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.service_manager import ServiceError, ServiceState
from ish.interfaces import daemon_control, launcher
from ish.interfaces import install as installs
from ish.interfaces.install import (
    CLIENTS,
    Claude,
    Completion,
    InstallError,
    Launcher,
    Nvim,
    Service,
    State,
    Vscode,
)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


class Zsh:
    """Stand in for an interactive zsh, which prints its folders of functions."""

    def __init__(
        self,
        *folders: Path,
        silent: bool = False,
        noise: str = "",
        fail: Exception | None = None,
    ) -> None:
        self.folders = folders
        self.silent = silent
        self.noise = noise
        self.fail = fail
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, words, **options):
        self.calls.append((words, options))
        if self.fail:
            raise self.fail
        printed = self.noise
        if not self.silent:
            joined = ":".join(str(folder) for folder in self.folders)
            printed += f"{installs.FPATH_MARK}{joined}\n"
        return subprocess.CompletedProcess(words, 0, printed, "")


class TestState:
    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (State(False), "not installed"),
            (State(False, "for /srv/fw"), "not installed, for /srv/fw"),
            (State(True), "installed"),
            (State(True, "running"), "installed, running"),
            (State(True, "/x", current=False), "installed, /x, not current"),
            (
                State(True, "/x", unused="zsh does not read that folder"),
                "installed, /x, but zsh does not read that folder",
            ),
        ],
    )
    def test_it_reads_as_a_person_says_it(self, state: State, said: str) -> None:
        assert state.said() == said

    @pytest.mark.parametrize(
        ("state", "settled"),
        [
            (State(True, "/x"), True),
            (State(False), False),
            (State(True, "/x", current=False), False),
            (State(True, "/x", unused="nothing reads it"), False),
        ],
    )
    def test_settled_is_installed_current_and_in_use(
        self, state: State, settled: bool
    ) -> None:
        assert state.settled is settled


class TestTheShapeOfATarget:
    def test_a_target_with_no_behavior_says_so(self) -> None:
        target = installs.Target()
        for step in (target.state, target.steps, target.install, target.uninstall):
            with pytest.raises(NotImplementedError):
                step()
        with pytest.raises(NotImplementedError):
            installs.Files().pairs()
        assert installs.Files().hints() == []

    def test_the_targets_come_in_the_order_a_person_reads_them(self) -> None:
        found = installs.targets(Path("/srv/fw"), "bash")
        assert list(found) == [
            "service",
            "launcher",
            "completion",
            "nvim",
            "vscode",
            "claude",
        ]
        assert all(target.summary for target in found.values())
        completion = found["completion"]
        assert isinstance(completion, Completion)
        assert completion.shell == "bash"


class TestThePackageShipsItsClients:
    def test_every_file_a_target_copies_is_in_the_package(self, home: Path) -> None:
        for target in (
            Completion("zsh", {}, home, Zsh(silent=True)),
            Completion("bash", {}, home),
        ):
            assert all(source.is_file() for source, _place in target.pairs())
        assert all(source.is_file() for source, _place in Nvim({}, home).pairs())
        assert {path.name for path in (CLIENTS / "nvim").glob("*.lua")} == set(
            installs.NVIM_MODULES
        )
        plugin = Claude({}, home).pairs()
        assert [
            str(source.relative_to(CLIENTS / "claude")) for source, _ in plugin
        ] == [
            ".claude-plugin/plugin.json",
            "skills/answer/SKILL.md",
            "skills/find/SKILL.md",
        ]


class TestCompletion:
    def test_zsh_gets_its_function_in_the_data_directory(self, home: Path) -> None:
        target = Completion(
            "zsh", {"XDG_DATA_HOME": str(home / "data")}, home, Zsh(silent=True)
        )
        place = home / "data" / "zsh" / "site-functions" / "_ish"
        assert target.state() == State(False)
        assert target.steps() == [f"write {place}"]
        assert not place.exists()
        lines = target.install()
        assert lines[0] == f"Wrote {place}"
        assert f"  fpath=({place.parent} $fpath)" in lines
        assert place.read_bytes() == (CLIENTS / "shell" / "_ish").read_bytes()
        assert target.state() == State(True, str(place.parent))

    def test_a_second_install_changes_nothing(self, home: Path) -> None:
        target = Completion("zsh", {}, home, Zsh(silent=True))
        target.install()
        ((_source, place),) = target.pairs()
        before = place.read_bytes()
        target.install()
        assert place.read_bytes() == before
        assert [path.name for path in place.parent.iterdir()] == ["_ish"]

    def test_bash_gets_the_file_that_bash_completion_loads(self, home: Path) -> None:
        target = Completion("bash", {}, home)
        place = home / ".local/share/bash-completion/completions/ish"
        lines = target.install()
        assert lines[0] == f"Wrote {place}"
        assert f"  source {place}" in lines
        assert place.read_bytes() == (CLIENTS / "shell" / "ish.bash").read_bytes()

    def test_the_shell_of_the_user_is_the_default(self, home: Path) -> None:
        assert Completion("", {"SHELL": "/usr/bin/zsh"}, home).shell == "zsh"
        assert Completion("bash", {"SHELL": "/usr/bin/zsh"}, home).shell == "bash"

    @pytest.mark.parametrize(
        ("environ", "named"),
        [({"SHELL": "/usr/bin/fish"}, "the shell fish"), ({}, "this shell")],
    )
    def test_a_shell_with_no_completion_is_named(
        self, environ: dict, named: str, home: Path
    ) -> None:
        target = Completion("", environ, home)
        state = target.state()
        assert not state.installed
        assert named in state.detail
        with pytest.raises(InstallError, match=named):
            target.install()
        with pytest.raises(InstallError, match="--shell zsh"):
            target.steps()

    def test_a_file_that_differs_is_not_current(self, home: Path) -> None:
        target = Completion("zsh", {}, home, Zsh(silent=True))
        target.install()
        ((_source, place),) = target.pairs()
        place.write_text("# an older completion\n")
        state = target.state()
        assert state.installed
        assert not state.current
        target.install()
        assert target.state().current

    def test_uninstall_removes_the_file_and_nothing_else(self, home: Path) -> None:
        target = Completion("zsh", {}, home, Zsh(silent=True))
        target.install()
        ((_source, place),) = target.pairs()
        other = place.parent / "_other"
        other.write_text("mine")
        assert target.uninstall() == [f"Removed {place}"]
        assert not place.exists()
        assert other.read_text() == "mine"
        assert target.uninstall() == ["completion is not installed."]

    def test_a_place_that_cannot_be_written_says_why(self, home: Path) -> None:
        target = Completion("zsh", {}, home, Zsh(silent=True))
        # A file stands where the folder of zsh must be.
        (home / ".local" / "share").mkdir(parents=True)
        (home / ".local" / "share" / "zsh").write_text("")
        with pytest.raises(InstallError, match="Cannot write"):
            target.install()

    def test_a_file_that_cannot_be_removed_says_why(
        self, home: Path, monkeypatch
    ) -> None:
        target = Completion("zsh", {}, home, Zsh(silent=True))
        target.install()

        def refuse(self: Path, *args, **kw) -> None:
            raise PermissionError("held")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(InstallError, match="Cannot remove .*held"):
            target.uninstall()


class TestWhetherZshReadsTheFolder:
    """The completion read as installed in a folder that zsh never reads."""

    def place(self, home: Path) -> Path:
        return home / ".local" / "share" / "zsh" / "site-functions"

    def test_a_folder_zsh_does_not_read_is_said(self, home: Path) -> None:
        zsh = Zsh(Path("/usr/share/zsh/site-functions"), home / "other")
        target = Completion("zsh", {}, home, zsh)
        lines = target.install()
        assert lines[1].startswith("zsh does not read that folder.")
        assert lines[2] == f"  fpath=({self.place(home)} $fpath)"
        state = target.state()
        assert state.installed
        assert not state.settled
        assert state.said() == (
            f"installed, {self.place(home)}, but zsh does not read that folder"
        )

    def test_a_folder_zsh_reads_needs_no_line(self, home: Path) -> None:
        zsh = Zsh(Path("/usr/share/zsh/site-functions"), self.place(home))
        target = Completion("zsh", {}, home, zsh)
        assert target.install()[1:] == ["zsh reads that folder. Open a new shell."]
        assert target.state() == State(True, str(self.place(home)))

    def test_what_a_shell_prints_at_its_start_is_passed_over(self, home: Path) -> None:
        zsh = Zsh(self.place(home), noise="\x1b[0mWelcome\nISH is not the mark\n")
        assert Completion("zsh", {}, home, zsh).reads(self.place(home)) is True

    def test_it_asks_an_interactive_zsh_with_no_input_and_a_limit(
        self, home: Path
    ) -> None:
        zsh = Zsh()
        Completion("zsh", {}, home, zsh).reads(self.place(home))
        ((words, options),) = zsh.calls
        assert words[:2] == ["zsh", "-ic"]
        assert "fpath" in words[2]
        assert options["stdin"] is subprocess.DEVNULL
        assert options["timeout"] == 10

    @pytest.mark.parametrize(
        "zsh",
        [
            Zsh(fail=FileNotFoundError("zsh")),
            Zsh(fail=subprocess.TimeoutExpired("zsh", 10)),
            Zsh(silent=True),
        ],
    )
    def test_a_zsh_that_cannot_answer_changes_nothing(self, home: Path, zsh) -> None:
        target = Completion("zsh", {}, home, zsh)
        assert target.reads(self.place(home)) is None
        assert target.install()[1].startswith("zsh must read that folder.")
        assert target.state() == State(True, str(self.place(home)))

    def test_bash_asks_no_zsh(self, home: Path) -> None:
        zsh = Zsh()
        target = Completion("bash", {}, home, zsh)
        target.install()
        assert target.state().settled
        assert zsh.calls == []

    def test_a_completion_that_is_not_installed_asks_no_zsh(self, home: Path) -> None:
        zsh = Zsh()
        assert Completion("zsh", {}, home, zsh).state() == State(False)
        assert zsh.calls == []


class Code:
    """Stand in for the ``code`` command of VS Code."""

    def __init__(
        self,
        listed: tuple[str, ...] = (),
        on_path: tuple[str, ...] = ("code",),
        fail: str = "",
        broken: bool = False,
    ) -> None:
        self.listed = list(listed)
        self.on_path = on_path
        self.fail = fail
        self.broken = broken
        self.calls: list[list[str]] = []

    def which(self, name: str) -> str | None:
        return f"/usr/bin/{name}" if name in self.on_path else None

    def run(self, words, **options):
        self.calls.append(words[1:])
        if self.broken:
            raise OSError("exec format error")
        if words[1] == self.fail:
            return subprocess.CompletedProcess(words, 1, "", "no network")
        if words[1] == "--install-extension":
            self.listed.append(f"{words[2]}@0.2.0")
        if words[1] == "--uninstall-extension":
            self.listed = [e for e in self.listed if not e.startswith(words[2])]
        return subprocess.CompletedProcess(words, 0, "\n".join(self.listed), "")


class TestVscode:
    def target(self, code: Code) -> Vscode:
        return Vscode(code.which, code.run)

    def test_the_state_is_the_version_vs_code_lists(self) -> None:
        code = Code(("ms-python.python@2026.1.0", "Davetothek.Ish@0.2.0"))
        assert self.target(code).state() == State(True, "version 0.2.0")
        assert code.calls == [["--list-extensions", "--show-versions"]]

    def test_an_extension_vs_code_does_not_list_is_not_installed(self) -> None:
        assert self.target(Code(("ms-python.python@1.0",))).state() == State(False)

    def test_a_machine_with_no_code_command_says_so(self) -> None:
        code = Code(on_path=())
        target = self.target(code)
        state = target.state()
        assert not state.installed
        assert "not on the PATH" in state.detail
        with pytest.raises(InstallError, match="Install 'code' command in PATH"):
            target.install()
        assert code.calls == []

    def test_a_listing_that_fails_reads_as_not_installed(self) -> None:
        state = self.target(Code(fail="--list-extensions")).state()
        assert not state.installed
        assert "failed: no network" in state.detail

    def test_install_takes_the_extension_from_the_marketplace(self) -> None:
        code = Code(on_path=("code", "ish-mcp"))
        target = self.target(code)
        assert target.steps() == [
            "run: code --install-extension davetothek.ish --force"
        ]
        assert code.calls == []
        lines = target.install()
        assert code.calls[0] == ["--install-extension", "davetothek.ish", "--force"]
        assert lines[0] == "Installed davetothek.ish 0.2.0."
        assert lines[-1] == "  /usr/bin/ish-mcp"
        assert target.state() == State(True, "version 0.2.0")

    def test_no_server_on_the_path_gives_no_line_for_it(self) -> None:
        assert self.target(Code()).install() == ["Installed davetothek.ish 0.2.0."]

    def test_a_refusal_of_vs_code_says_why(self) -> None:
        with pytest.raises(InstallError, match="failed: no network"):
            self.target(Code(fail="--install-extension")).install()
        with pytest.raises(InstallError, match="Cannot run /usr/bin/code"):
            self.target(Code(broken=True)).install()

    def test_uninstall_removes_the_extension(self) -> None:
        code = Code(("davetothek.ish@0.2.0",))
        target = self.target(code)
        assert target.uninstall() == ["Removed davetothek.ish from VS Code."]
        assert code.calls[-1] == ["--uninstall-extension", "davetothek.ish"]
        assert target.uninstall() == ["vscode is not installed."]
        assert code.calls[-1] == ["--list-extensions", "--show-versions"]


class TestClaude:
    def test_the_plugin_goes_to_the_skills_folder_of_claude_code(
        self, home: Path
    ) -> None:
        target = Claude({}, home)
        root = home / ".claude" / "skills" / "ish"
        assert target.state() == State(False)
        lines = target.install()
        assert lines[:4] == [
            f"Wrote {root / '.claude-plugin' / 'plugin.json'}",
            f"Wrote {root / 'skills' / 'answer' / 'SKILL.md'}",
            f"Wrote {root / 'skills' / 'find' / 'SKILL.md'}",
            f"Wrote {root / '.mcp.json'}",
        ]
        assert "ish@skills-dir" in lines[4]
        assert len(lines) == 5
        assert target.state() == State(True, str(root))
        shipped = CLIENTS / "claude" / "skills" / "find" / "SKILL.md"
        assert (root / "skills" / "find" / "SKILL.md").read_bytes() == (
            shipped.read_bytes()
        )

    def test_the_config_directory_of_claude_code_can_be_named(self, home: Path) -> None:
        target = Claude({"CLAUDE_CONFIG_DIR": str(home / "cfg")}, home)
        assert target.root() == home / "cfg" / "skills" / "ish"

    def test_the_plugin_brings_one_server_for_both_places(self, home: Path) -> None:
        """Claude installed ish and ish-remote, two servers with the same tools."""
        target = Claude({}, home)
        target.install()
        config = json.loads((target.root() / ".mcp.json").read_text())
        assert config == {"mcpServers": {"ish": {"command": "ish", "args": ["mcp"]}}}

    def test_a_server_registered_by_hand_is_named(self, home: Path) -> None:
        home.mkdir()
        servers = {"ish": {"command": "ish-mcp"}, "ish-remote": {}, "other": {}}
        (home / ".claude.json").write_text(json.dumps({"mcpServers": servers}))
        lines = Claude({}, home).install()
        assert lines[5:] == [
            "You registered the MCP server ish by hand, and the plugin brings "
            "its tools too. Remove yours:",
            "  claude mcp remove ish -s user",
            "You registered the MCP server ish-remote by hand, and the plugin "
            "brings its tools too. Remove yours:",
            "  claude mcp remove ish-remote -s user",
        ]

    def test_a_named_config_directory_holds_its_own_registrations(
        self, home: Path
    ) -> None:
        config = home / "cfg"
        config.mkdir(parents=True)
        (config / ".claude.json").write_text('{"mcpServers": {"ish": {}}}')
        (home / ".claude.json").write_text("{}")
        target = Claude({"CLAUDE_CONFIG_DIR": str(config)}, home)
        assert target.install()[-1] == "  claude mcp remove ish -s user"

    @pytest.mark.parametrize("text", ["not json", "[]", '{"mcpServers": 3}', "{}"])
    def test_a_registration_file_that_cannot_be_read_names_nothing(
        self, home: Path, text: str
    ) -> None:
        home.mkdir()
        (home / ".claude.json").write_text(text)
        assert len(Claude({}, home).install()) == 5

    def test_uninstall_removes_the_plugin_folder(self, home: Path) -> None:
        target = Claude({}, home)
        target.install()
        other = home / ".claude" / "skills" / "mine"
        other.mkdir()
        assert len(target.uninstall()) == 4
        assert not target.root().exists()
        assert other.is_dir()
        assert target.uninstall() == ["claude is not installed."]

    def test_uninstall_keeps_a_file_that_is_not_its_own(self, home: Path) -> None:
        target = Claude({}, home)
        target.install()
        (target.root() / "skills" / "mine.md").write_text("mine")
        target.uninstall()
        left = sorted(
            str(p.relative_to(target.root())) for p in target.root().rglob("*")
        )
        assert left == ["skills", "skills/mine.md"]


class TestThePluginItShips:
    """Claude Code reads the manifest and the head of each skill."""

    def test_the_manifest_names_the_plugin_and_its_skills(self) -> None:
        manifest = json.loads(
            (CLIENTS / "claude" / ".claude-plugin" / "plugin.json").read_text()
        )
        assert manifest["name"] == "ish"
        assert manifest["skills"] == ["./skills"]
        assert manifest["description"]

    @pytest.mark.parametrize("skill", ["find", "answer"])
    def test_each_skill_has_a_name_and_says_when_to_use_it(self, skill: str) -> None:
        text = (CLIENTS / "claude" / "skills" / skill / "SKILL.md").read_text()
        head = text.split("---\n")[1]
        assert f"name: {skill}\n" in head
        assert "description:" in head
        assert "Use it when" in head

    def test_the_skills_name_tools_that_the_server_has(self) -> None:
        from ish.interfaces.mcp import server
        from ish.settings import Settings

        makers = (
            server.search_tool,
            server.listing_tool,
            server.exists_tool,
            server.ask_tool,
        )
        tools = set()
        for make in makers:
            takes = make.__code__.co_argcount
            tools.add((make() if takes == 0 else make(Settings())).name)
        text = "".join(
            (CLIENTS / "claude" / "skills" / skill / "SKILL.md").read_text()
            for skill in ("find", "answer")
        )
        assert tools == {"search_code", "list", "index_exists", "ask"}
        assert all(f"`{name}`" in text for name in tools)


class TestNvim:
    def folder(self, data: Path) -> Path:
        return data / "site" / "pack" / "ish" / "start" / "ish" / "lua" / "utils"

    def test_the_modules_go_to_a_package_neovim_loads(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        folder = self.folder(home / ".local" / "share" / "nvim")
        lines = target.install()
        modules = [f"Wrote {folder / name}" for name in installs.NVIM_MODULES]
        assert lines[: len(modules)] == modules
        assert any("<Plug>(ish-search)" in line for line in lines)
        assert any("require('utils.ish').search()" in line for line in lines)
        assert any("require('utils.ish_ask').ask()" in line for line in lines)
        for name in installs.NVIM_MODULES:
            assert (folder / name).read_bytes() == (
                CLIENTS / "nvim" / name
            ).read_bytes()
        assert target.state() == State(True, str(folder.parent.parent))

    def test_a_plugin_file_defines_the_command_at_the_start_of_neovim(
        self, home: Path
    ) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        package = home / ".local" / "share" / "nvim" / "site" / "pack" / "ish" / "start"
        plugin = package / "ish" / "plugin" / "ish.lua"
        assert (
            plugin.read_bytes()
            == (CLIENTS / "nvim" / "plugin" / "ish.lua").read_bytes()
        )
        target.uninstall()
        assert not plugin.exists()
        assert not (package / "ish").exists()

    def test_neovim_finds_the_health_check_in_the_package(self, home: Path) -> None:
        """``:checkhealth ish`` looks for this path in each package."""
        target = Nvim({}, home, "linux")
        target.install()
        package = home / ".local" / "share" / "nvim" / "site" / "pack" / "ish" / "start"
        health = package / "ish" / "lua" / "ish" / "health.lua"
        shipped = CLIENTS / "nvim" / "lua" / "ish" / "health.lua"
        assert health.read_bytes() == shipped.read_bytes()
        plugin = package / "ish" / "plugin" / "ish.lua"
        assert target.uninstall()[-1] == f"Removed {health} and {plugin}"
        assert not health.exists()

    def test_uninstall_names_one_of_the_two_files_alone(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        (_health, plugin) = (place for _source, place in target.pairs()[-2:])
        for _source, place in target.pairs()[:-1]:
            place.unlink()
        assert target.uninstall() == [f"Removed {plugin}"]

    def test_the_state_names_the_package_folder(self, home: Path) -> None:
        """The files go to two folders, so the state names the one above both."""
        target = Nvim({}, home, "linux")
        target.install()
        state = target.state()
        assert state.detail.endswith("pack/ish/start/ish")
        for _source, place in target.pairs()[:-1]:
            place.unlink()
        only_plugin = target.state()
        assert only_plugin.installed
        assert not only_plugin.current
        assert only_plugin.detail == state.detail

    def test_the_directories_follow_the_environment(self, home: Path) -> None:
        environ = {"XDG_DATA_HOME": str(home / "d"), "NVIM_APPNAME": "lazy"}
        ((_source, place), *_rest) = Nvim(environ, home, "linux").pairs()
        assert place == self.folder(home / "d" / "lazy") / "ish.lua"

    def test_windows_keeps_the_data_of_neovim_in_local_appdata(
        self, home: Path
    ) -> None:
        named = Nvim({"LOCALAPPDATA": str(home / "Local")}, home, "win32")
        assert named.pairs()[0][1] == self.folder(home / "Local" / "nvim-data") / (
            "ish.lua"
        )
        default = Nvim({}, home, "win32")
        local = home / "AppData" / "Local"
        assert default.pairs()[0][1] == self.folder(local / "nvim-data") / "ish.lua"

    def test_a_copy_in_the_config_of_the_user_is_named(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        assert not any("copy of your own" in line for line in target.install())
        own = home / ".config" / "nvim" / "lua" / "utils" / "ish.lua"
        own.parent.mkdir(parents=True)
        own.write_text("-- mine")
        said = [line for line in target.install() if "copy of your own" in line]
        assert said == [
            f"{own} is a copy of your own, which Neovim loads first. "
            "Remove it to use this one."
        ]
        assert own.read_text() == "-- mine"

    def test_a_module_that_is_missing_is_not_current(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        target.pairs()[3][1].unlink()
        state = target.state()
        assert state.installed
        assert not state.current

    def test_uninstall_removes_the_package(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        pack = home / ".local" / "share" / "nvim" / "site" / "pack"
        other = pack / "mine" / "start"
        other.mkdir(parents=True)
        lines = target.uninstall()
        assert len(lines) == len(installs.NVIM_MODULES) + 1
        assert not (pack / "ish").exists()
        assert other.is_dir()
        assert target.state() == State(False)

    def test_uninstall_keeps_a_file_that_is_not_its_own(self, home: Path) -> None:
        target = Nvim({}, home, "linux")
        target.install()
        folder = self.folder(home / ".local" / "share" / "nvim")
        (folder / "mine.lua").write_text("-- mine")
        target.uninstall()
        assert [path.name for path in folder.iterdir()] == ["mine.lua"]


class Manager:
    def __init__(self, state: ServiceState | None = None, fail: str = "") -> None:
        self._state = state
        self.fail = fail
        self.calls: list[tuple] = []

    def state(self) -> ServiceState:
        if self._state is None:
            raise OSError("no session bus")
        return self._state

    def install(self, path: str) -> None:
        if self.fail:
            raise ServiceError(self.fail)
        self.calls.append(("install", path))

    def uninstall(self) -> None:
        if self.fail:
            raise ServiceError(self.fail)
        self.calls.append(("uninstall",))


class TestService:
    @pytest.mark.parametrize(
        ("state", "said"),
        [
            (ServiceState(False, False, False), "not installed"),
            (ServiceState(True, True, True), "installed, running"),
            (ServiceState(True, True, False), "installed, stopped"),
            (
                ServiceState(True, False, False),
                "installed, does not start at login, not current",
            ),
            (None, "not installed, cannot read the service: no session bus"),
        ],
    )
    def test_the_state_comes_from_the_system(self, state, said: str) -> None:
        assert Service(Manager(state)).state().said() == said

    def test_install_starts_the_service_with_the_path_of_the_shell(self) -> None:
        manager = Manager()
        target = Service(manager, {"PATH": "/usr/bin"})
        assert target.install() == [
            "Installed. The service starts now, and at each login."
        ]
        assert manager.calls == [("install", "/usr/bin")]

    def test_the_service_takes_over_from_a_daemon_that_runs(self, monkeypatch) -> None:
        """The new service found the daemon of the window, and ended at once."""
        manager = Manager()

        def asked() -> bool:
            manager.calls.append(("other daemon?",))
            return True

        monkeypatch.setattr(daemon_control, "other_daemon_runs", asked)

        def restart(say) -> None:
            manager.calls.append(("restart",))
            say("Stopped the ish daemon.")

        monkeypatch.setattr(daemon_control, "restart_daemon", restart)
        assert Service(manager, {"PATH": "/usr/bin"}).install() == [
            "Installed. The service starts now, and at each login.",
            "Stopped the ish daemon.",
        ]
        # Ask before the install, which starts a daemon of its own. The restart starts
        # the daemon through the service, so it comes after the install.
        assert manager.calls == [
            ("other daemon?",),
            ("install", "/usr/bin"),
            ("restart",),
        ]

    def test_a_daemon_that_does_not_end_leaves_the_service_installed(
        self, monkeypatch
    ) -> None:
        def restart(_say) -> None:
            raise daemon_control.CannotStop("An ish daemon still runs.")

        monkeypatch.setattr(daemon_control, "other_daemon_runs", lambda: True)
        monkeypatch.setattr(daemon_control, "restart_daemon", restart)
        installed, failed = Service(Manager(), {}).install()
        assert installed.startswith("Installed.")
        assert "An ish daemon still runs." in failed
        assert failed.endswith("To try again, run: ish daemon restart")

    def test_a_refusal_of_the_system_says_why(self) -> None:
        target = Service(Manager(fail="systemctl failed"), {})
        with pytest.raises(InstallError, match="systemctl failed"):
            target.install()
        with pytest.raises(InstallError, match="systemctl failed"):
            target.uninstall()

    def test_uninstall_removes_the_service(self) -> None:
        manager = Manager()
        assert Service(manager).uninstall() == ["Removed the service."]
        assert manager.calls == [("uninstall",)]

    def test_the_steps_name_the_command_of_the_service(self) -> None:
        (step,) = Service(Manager()).steps()
        assert step.endswith("-P -m ish.interfaces.daemon")

    def test_the_manager_of_this_system_is_the_default(self, monkeypatch) -> None:
        manager = Manager(ServiceState(True, True, True))
        monkeypatch.setattr(bootstrap, "build_service_manager", lambda: manager)
        assert Service().state().said() == "installed, running"


class TestLauncher:
    def test_it_writes_the_launcher_of_the_tree(self, tmp_path: Path) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        place = tmp_path / "menu" / "ish-fw.desktop"
        made: list[Path] = []

        def make(given: Path) -> Path:
            made.append(given)
            place.parent.mkdir()
            place.write_text("[Desktop Entry]")
            return place

        target = Launcher(tree, lambda _tree: place, make)
        assert target.state() == State(False, f"for {tree}")
        assert target.steps() == [f"write {place}"]
        assert target.install() == [f"Wrote {place}"]
        assert made == [tree]
        assert target.state() == State(True, str(place))
        assert target.uninstall() == [f"Removed {place}"]
        assert not place.exists()
        assert target.uninstall() == ["launcher is not installed."]

    def test_the_launcher_of_macos_is_a_folder(self, tmp_path: Path) -> None:
        bundle = tmp_path / "ish — fw.app"
        (bundle / "Contents").mkdir(parents=True)
        target = Launcher(tmp_path, lambda _tree: bundle)
        assert target.uninstall() == [f"Removed {bundle}"]
        assert not bundle.exists()

    def test_a_tree_that_is_no_directory_is_refused(self, tmp_path: Path) -> None:
        target = Launcher(tmp_path / "gone", lambda _tree: tmp_path / "x")
        with pytest.raises(InstallError, match="is no directory"):
            target.install()

    def test_a_refusal_of_the_system_says_why(self, tmp_path: Path) -> None:
        def refuse(_tree: Path) -> Path:
            raise launcher.LauncherError("PowerShell could not make the shortcut")

        target = Launcher(tmp_path, lambda _tree: tmp_path / "x", refuse)
        with pytest.raises(InstallError, match="PowerShell"):
            target.install()

    def test_a_launcher_that_cannot_be_removed_says_why(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        place = tmp_path / "ish-fw.desktop"
        place.write_text("")

        def refuse(self: Path, *args, **kw) -> None:
            raise PermissionError("held")

        monkeypatch.setattr(Path, "unlink", refuse)
        with pytest.raises(InstallError, match="Cannot remove .*held"):
            Launcher(tmp_path, lambda _tree: place).uninstall()

    def test_the_menu_of_this_system_is_the_default(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "fw"
        tree.mkdir()
        made: list[Path] = []

        def install_for(given: Path) -> Path:
            made.append(given)
            return launcher.placed(given)

        monkeypatch.setattr(launcher, "install_for", install_for)
        target = Launcher(tree)
        assert target.steps() == [f"write {launcher.placed(tree)}"]
        assert target.install() == [f"Wrote {launcher.placed(tree)}"]
        assert made == [tree]
