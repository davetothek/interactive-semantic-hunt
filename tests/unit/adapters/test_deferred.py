"""Test the entries of a registry that import their module at the first use."""

import subprocess
import sys

import pytest

from ish.adapters._deferred import Backends, Deferred
from ish.adapters.parser.docx import DocxParser


class TestDeferred:
    def test_a_call_builds_what_the_name_stands_for(self) -> None:
        build = Deferred("ish.adapters.parser", "docx:DocxParser")
        assert isinstance(build(), DocxParser)

    def test_the_arguments_reach_it(self) -> None:
        build = Deferred("xml.etree", "ElementTree:Element")
        assert build("a", {"b": "1"}, c="2").attrib == {"b": "1", "c": "2"}

    def test_it_names_the_module_and_the_class(self) -> None:
        build = Deferred("ish.adapters.parser", "docx:DocxParser")
        assert build.__module__ == DocxParser.__module__
        assert build.__qualname__ == DocxParser.__qualname__

    def test_a_name_that_the_module_does_not_hold_fails(self) -> None:
        with pytest.raises(AttributeError, match="Nothing"):
            Deferred("ish.adapters.parser", "docx:Nothing").load()


class TestBackends:
    @pytest.fixture()
    def held(self) -> Backends[type]:
        return Backends(
            "collections", {"mapping": "abc:Mapping", "sequence": "abc:Sequence"}
        )

    def test_an_entry_is_the_class_itself(self, held: Backends[type]) -> None:
        from collections.abc import Mapping

        assert held["mapping"] is Mapping
        assert held.get("mapping") is Mapping
        assert list(held.values())[0] is Mapping

    def test_a_name_with_no_entry_is_absent(self, held: Backends[type]) -> None:
        assert "float" not in held
        assert held.get("float") is None
        with pytest.raises(KeyError):
            held["float"]

    def test_the_names_keep_their_order(self, held: Backends[type]) -> None:
        assert list(held) == ["mapping", "sequence"]
        assert len(held) == 2

    def test_a_program_can_add_and_remove_a_backend(self, held: Backends[type]) -> None:
        held["float"] = float
        assert held["float"] is float
        del held["mapping"]
        assert list(held) == ["sequence", "float"]

    def test_the_names_alone_import_nothing(self) -> None:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "from ish.adapters.language_model import LANGUAGE_MODELS\n"
                "print(*sorted(LANGUAGE_MODELS))\n"
                "print('anthropic' in LANGUAGE_MODELS, len(LANGUAGE_MODELS))\n"
                "print(*(m for m in sys.modules "
                "if m.startswith('ish.adapters.language_model.')))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stdout.splitlines() == [
            "anthropic claude-cli ollama",
            "True 3",
            "",
        ]
