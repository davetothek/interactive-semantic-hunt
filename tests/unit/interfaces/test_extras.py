"""Test the install of an extra of ish, as uv, pipx, or pip makes it."""

import subprocess
from pathlib import Path

import pytest

from ish.interfaces import extras
from ish.interfaces.extras import PACKAGE, Plan, install, plan, specs

REQUIRES = [
    "numpy>=2.5.2",
    "nicegui>=2.0 ; extra == 'gui'",
    "pywebview>=5.0 ; extra == 'gui'",
    f"{PACKAGE}[gui] ; extra == 'gui-qt'",
    "pywebview[qt]>=5.0 ; extra == 'gui-qt'",
    f'{PACKAGE}[gui] ; extra == "gui-gtk"',
    "pywebview[gtk]>=5.0 ; extra == 'gui-gtk'",
]


def requires(name: str) -> list[str]:
    assert name == PACKAGE
    return REQUIRES


class TestSpecs:
    def test_an_extra_gives_its_packages(self) -> None:
        assert specs("gui", requires) == ["nicegui>=2.0", "pywebview>=5.0"]

    def test_an_extra_that_names_another_opens_it(self) -> None:
        assert specs("gui-qt", requires) == [
            "nicegui>=2.0",
            "pywebview>=5.0",
            "pywebview[qt]>=5.0",
        ]
        assert specs("gui-gtk", requires)[-1] == "pywebview[gtk]>=5.0"

    def test_an_unknown_extra_and_no_metadata_give_nothing(self) -> None:
        assert specs("nonesuch", requires) == []
        assert specs("gui", lambda _name: None) == []

    def test_the_metadata_of_this_package_names_the_window(self) -> None:
        assert "pywebview[qt]>=5.0" in specs("gui-qt")


def receipt(prefix: Path, requirement: str) -> Path:
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "uv-receipt.toml").write_text(f"[tool]\nrequirements = [{requirement}]\n")
    return prefix


class TestPlan:
    def test_a_uv_tool_from_pypi_installs_again_with_the_extra(
        self, tmp_path: Path
    ) -> None:
        prefix = receipt(
            tmp_path,
            f'{{ name = "{PACKAGE}", extras = ["ldap"], specifier = ">=0.17" }}',
        )
        made = plan("gui-qt", prefix=prefix, requires=requires)
        assert made == Plan(
            ["uv", "tool", "install", "--force", f"{PACKAGE}[gui-qt,ldap]>=0.17"],
            lasting=True,
        )

    def test_a_uv_tool_from_a_folder_adds_the_packages_in_place(
        self, tmp_path: Path
    ) -> None:
        prefix = receipt(tmp_path, f'{{ name = "{PACKAGE}", directory = "/src/ish" }}')
        made = plan("gui-qt", prefix=prefix, executable="/py", requires=requires)
        assert made.words[:5] == ["uv", "pip", "install", "--python", "/py"]
        assert made.words[-1] == "pywebview[qt]>=5.0"
        assert made.lasting is False

    @pytest.mark.parametrize(
        "text",
        ["not toml [", "[tool]\n", '[tool]\nrequirements = [{ name = "other" }]\n'],
    )
    def test_a_receipt_that_cannot_be_read_adds_in_place(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "uv-receipt.toml").write_text(text)
        made = plan("gui", prefix=tmp_path, executable="/py", requires=requires)
        assert made.words[:3] == ["uv", "pip", "install"]
        assert made.lasting is False

    def test_pipx_injects_the_packages(self, tmp_path: Path) -> None:
        (tmp_path / "pipx_metadata.json").write_text("{}")
        made = plan("gui", prefix=tmp_path, requires=requires)
        assert made == Plan(
            ["pipx", "inject", PACKAGE, "nicegui>=2.0", "pywebview>=5.0"], lasting=True
        )

    def test_another_environment_uses_uv_when_there_is_one(
        self, tmp_path: Path
    ) -> None:
        made = plan(
            "gui",
            prefix=tmp_path,
            executable="/py",
            which=lambda name: "/bin/uv" if name == "uv" else None,
            requires=requires,
        )
        assert made.words == [
            "uv",
            "pip",
            "install",
            "--python",
            "/py",
            "nicegui>=2.0",
            "pywebview>=5.0",
        ]

    def test_another_environment_uses_pip_with_no_uv(self, tmp_path: Path) -> None:
        made = plan(
            "gui",
            prefix=tmp_path,
            executable="/py",
            which=lambda _n: None,
            requires=requires,
        )
        assert made.words == [
            "/py",
            "-P",
            "-m",
            "pip",
            "install",
            "nicegui>=2.0",
            "pywebview>=5.0",
        ]

    def test_the_line_quotes_what_a_shell_would_read(self) -> None:
        made = Plan(["pipx", "inject", PACKAGE, "pywebview[qt]>=5.0"], lasting=True)
        assert made.line() == f"pipx inject {PACKAGE} 'pywebview[qt]>=5.0'"

    def test_the_environment_of_this_run_is_the_default(self) -> None:
        assert plan("gui").words


class TestInstall:
    def test_it_runs_the_command_and_says_whether_it_worked(self) -> None:
        ran: list[list[str]] = []

        def run(words, check, cwd):
            ran.append(words)
            return subprocess.CompletedProcess(words, 0 if len(ran) == 1 else 1)

        chosen = Plan(["pipx", "inject", PACKAGE, "nicegui"], lasting=True)
        assert install(chosen, run) is True
        assert install(chosen, run) is False
        assert ran[0] == chosen.words

    def test_a_tool_that_is_not_there_fails(self) -> None:
        def missing(words, check, cwd):
            raise FileNotFoundError("pipx")

        assert install(Plan(["pipx"], lasting=True), missing) is False

    def test_the_module_reads_no_third_party_library(self) -> None:
        source = Path(extras.__file__).read_text()
        assert "packaging" not in source.split('"""', 2)[2].split("PACKAGE =")[0]


class TestPlanUnderMise:
    def test_mise_adds_the_packages_in_place_and_says_it_does_not_last(
        self, tmp_path: Path
    ) -> None:
        """mise builds the environment again on each upgrade."""
        prefix = tmp_path / "mise" / "installs" / f"pipx-{PACKAGE}" / "0.17.0"
        receipt(prefix, f'{{ name = "{PACKAGE}" }}')
        made = plan(
            "gui",
            prefix=prefix,
            executable="/py",
            requires=requires,
            environ={"MISE_DATA_DIR": str(tmp_path / "mise")},
        )
        assert made.words[:5] == ["uv", "pip", "install", "--python", "/py"]
        assert made.lasting is False
