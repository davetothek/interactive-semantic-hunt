"""Test the query-scope filters and the words a query carries them in."""

from pathlib import Path

import pytest

from ish.application.categories import by_language
from ish.application.filters import (
    UNDER_OUTSIDE,
    UNDER_REFUSAL,
    Filters,
    build_result_filter,
    parse_query,
    parse_under,
    refused,
    under_path,
    under_reaches,
    with_named_labels,
)
from ish.application.ports.vector_store import file_test
from ish.domain.chunk import Chunk

# What the registered languages hold, as bootstrap reads it off them.
HOLDS = by_language({"markdown": "doc", "yaml": "config"})


def make_chunk(path: str, language: str = "python") -> Chunk:
    return Chunk(
        path=Path(path),
        text="x",
        kind="function",
        language=language,
        symbol="x",
        start_line=1,
        end_line=1,
    )


class TestParseQuery:
    """Verify filters written into the query text."""

    def test_plain_query_is_untouched(self) -> None:
        assert parse_query("state machine") == ("state machine", Filters())

    def test_language_is_taken_out(self) -> None:
        assert parse_query("lang:cpp state machine") == (
            "state machine",
            Filters(lang=("cpp",)),
        )

    def test_several_languages(self) -> None:
        text, filters = parse_query("a lang:cpp lang:yaml b")
        assert filters.lang == ("cpp", "yaml")
        # The gaps the removed words left must not survive.
        assert text == "a b"

    def test_comma_separated_languages(self) -> None:
        assert parse_query("lang:cpp,yaml x")[1].lang == ("cpp", "yaml")

    def test_path_expression(self) -> None:
        assert parse_query("under:/src/ x") == ("x", Filters(under="/src/"))

    def test_type_is_taken_out(self) -> None:
        assert parse_query("type:doc install") == ("install", Filters(type=("doc",)))

    def test_comma_separated_types(self) -> None:
        assert parse_query("type:doc,test x")[1].type == ("doc", "test")

    def test_all_three_together(self) -> None:
        text, filters = parse_query("lang:cpp type:test under:/src/ errors")
        assert text == "errors"
        assert filters == Filters(lang=("cpp",), under="/src/", type=("test",))

    def test_a_dangling_key_is_left_alone(self) -> None:
        """`lang:` with nothing after it is ordinary text."""
        assert parse_query("lang: dangling")[0] == "lang: dangling"

    def test_a_colon_inside_a_word_is_not_a_filter(self) -> None:
        assert parse_query("slang:cpp") == ("slang:cpp", Filters())

    def test_only_a_filter_leaves_no_query(self) -> None:
        assert parse_query("lang:cpp")[0] == ""


class TestDescribeFilters:
    """Verify what the interface shows the user."""

    def test_nothing_active(self) -> None:
        assert Filters().describe() == ""

    def test_language_only(self) -> None:
        assert Filters(lang=("cpp",)).describe() == "lang: cpp"

    def test_every_filter(self) -> None:
        described = Filters(("cpp", "yaml"), "/src/", ("doc",)).describe()
        assert "cpp, yaml" in described
        assert "/src/" in described
        assert "doc" in described

    def test_the_words_of_the_filters_read_back_to_the_same_filters(self) -> None:
        filters = Filters(("cpp",), "src/", ("doc", "test"), ("hwe,sys", "specs"))
        words = filters.words()
        assert words == ("lang:cpp type:doc,test label:hwe,sys label:specs under:src/")
        assert parse_query(words) == ("", filters)
        assert Filters().words() == ""

    def test_empty_filters_are_falsy(self) -> None:
        assert not Filters()
        assert Filters(type=("doc",))


class TestOrElse:
    """Verify that a typed filter overrides the configured one."""

    def test_empty_falls_back(self) -> None:
        base = Filters(lang=("python",), under="/src/", type=("code",))
        assert Filters().or_else(base) == base

    def test_each_field_wins_on_its_own(self) -> None:
        base = Filters(lang=("python",), under="/src/")
        merged = Filters(lang=("cpp",)).or_else(base)
        assert merged.lang == ("cpp",)
        # A field the query did not mention keeps the configured value.
        assert merged.under == "/src/"


class TestTypeFilter:
    """Verify the type filter narrows results."""

    @staticmethod
    def _chunks() -> list[Chunk]:
        return [
            make_chunk("/p/src/a.py", "python"),
            make_chunk("/p/README.md", "markdown"),
            make_chunk("/p/tests/test_a.py", "python"),
            make_chunk("/p/deploy.yaml", "yaml"),
        ]

    def test_one_type(self) -> None:
        keep = build_result_filter(Filters(type=("doc",)), HOLDS)
        assert keep is not None
        assert [c.path.name for c in self._chunks() if keep(c)] == ["README.md"]

    def test_several_types(self) -> None:
        keep = build_result_filter(Filters(type=("doc", "test")), HOLDS)
        assert keep is not None
        kept = {c.path.name for c in self._chunks() if keep(c)}
        assert kept == {"README.md", "test_a.py"}

    def test_type_and_language_both_apply(self) -> None:
        keep = build_result_filter(Filters(lang=("python",), type=("code",)))
        assert keep is not None
        assert [c.path.name for c in self._chunks() if keep(c)] == ["a.py"]

    def test_no_type_keeps_everything(self) -> None:
        assert build_result_filter(Filters()) is None


class TestUnderTheShownPath:
    """Verify `under` matches the path a person sees, when the caller gives one."""

    @staticmethod
    def shown(path: Path) -> str:
        hidden = Path("/data/ish/trees")
        if hidden in path.parents:
            return "/" + path.relative_to(hidden).as_posix()
        return path.as_posix()

    def test_a_file_of_a_tree_matches_by_its_name(self) -> None:
        keep = build_result_filter(Filters(under="^/hwe/"), shown=self.shown)
        assert keep is not None
        assert keep(make_chunk("/data/ish/trees/hwe/fw/a.py", "python"))
        assert not keep(make_chunk("/data/ish/trees/sys/fw/a.py", "python"))

    def test_the_hidden_root_matches_nothing(self) -> None:
        keep = build_result_filter(Filters(under="/data/ish/"), shown=self.shown)
        assert keep is not None
        assert not keep(make_chunk("/data/ish/trees/hwe/fw/a.py", "python"))

    def test_a_comma_names_several_folders(self) -> None:
        keep = build_result_filter(Filters(under="^/hwe/,sys"), shown=self.shown)
        assert keep is not None
        kept = [
            path
            for path in [
                "/data/ish/trees/hwe/fw/a.py",
                "/data/ish/trees/sys/fw/a.py",
                "/data/ish/trees/swe/fw/a.py",
            ]
            if keep(make_chunk(path, "python"))
        ]
        assert kept == ["/data/ish/trees/hwe/fw/a.py", "/data/ish/trees/sys/fw/a.py"]

    def test_a_file_on_the_disk_matches_its_whole_path(self) -> None:
        keep = build_result_filter(Filters(under="/p/src/"), shown=self.shown)
        assert keep is not None
        assert keep(make_chunk("/p/src/a.py", "python"))


class TestUnderIsADirectory:
    """Verify `under` keeps a path at or under a directory, on a whole step."""

    @staticmethod
    def kept(under: str, *paths: str) -> list[str]:
        keep = build_result_filter(Filters(under=under), shown=lambda p: p.as_posix())
        assert keep is not None
        return [path for path in paths if keep(make_chunk(path))]

    def test_a_directory_keeps_what_is_under_it(self) -> None:
        assert self.kept("src/ish", "/src/ish/x.py", "/src/ish/a/y.py") == [
            "/src/ish/x.py",
            "/src/ish/a/y.py",
        ]

    def test_a_directory_of_a_longer_name_is_not_under_it(self) -> None:
        assert self.kept("src/ish", "/src/ishmael/x.py", "/src/ish.py") == []

    def test_a_directory_in_the_middle_of_a_path_is_not_its_top(self) -> None:
        assert self.kept("/src/", "/lib/src/x.py") == []

    def test_a_path_at_the_directory_passes(self) -> None:
        assert self.kept("src/a.py", "/src/a.py", "/src/a.pyc") == ["/src/a.py"]

    def test_a_comma_list_keeps_each_directory(self) -> None:
        paths = ("/src/ish/x.py", "/docs/a.md", "/tests/t.py")
        assert self.kept("src/ish/,docs/", *paths) == ["/src/ish/x.py", "/docs/a.md"]

    @pytest.mark.parametrize(
        "under",
        [
            "src",
            "/src",
            "src/",
            "/src/",
            "^/src/",
            "^src",
            "./src",
            "./src/",
            "src/**",
            "/src/**",
            " src ",
            "src/./",
            "src//",
        ],
    )
    def test_each_decoration_names_the_same_directory(self, under: str) -> None:
        assert parse_under(under) == ("src",)
        assert self.kept(under, "/src/x.py", "/srcs/x.py") == ["/src/x.py"]

    @pytest.mark.parametrize("under", ["/", "^", "^/", "./", "/**"])
    def test_the_root_narrows_nothing(self, under: str) -> None:
        assert parse_under(under) == ("",)
        assert build_result_filter(Filters(under=under)) is None

    def test_an_empty_value_names_no_directory(self) -> None:
        assert parse_under("") == ()
        assert parse_under(" , ") == ()

    def test_each_directory_counts_once(self) -> None:
        assert parse_under("src,/src/,docs") == ("src", "docs")

    @pytest.mark.parametrize("given", ["^/specs/$", "specs$", "/specs/**$"])
    def test_a_trailing_anchor_is_no_part_of_the_path(self, given: str) -> None:
        assert parse_under(given) == ("specs",)

    @pytest.mark.parametrize(
        ("under", "kept"),
        [
            ("lib/c++/", "/lib/c++/x.cpp"),
            ("(old)/", "/(old)/x.py"),
            ("[draft]", "/[draft]/x.md"),
            ("a{1}/b+c/$x", "/a{1}/b+c/$x/y.py"),
        ],
    )
    def test_a_character_of_a_name_is_literal(self, under: str, kept: str) -> None:
        assert self.kept(under, kept, "/lib/c/x.cpp", "/old/x.py") == [kept]

    @pytest.mark.parametrize("given", [".*", "(a|b)/", "a?", "a\\d", "src/**/x"])
    def test_a_pattern_is_refused(self, given: str) -> None:
        with pytest.raises(ValueError, match="takes a directory path"):
            parse_under(given)

    @pytest.mark.parametrize("character", list("*?|\\"))
    def test_each_pattern_character_is_refused(self, character: str) -> None:
        given = f"src/a{character}b/"
        with pytest.raises(ValueError, match="takes a directory path") as raised:
            parse_under(given)
        # A fixed text repeats nothing of the value.
        assert str(raised.value) == UNDER_REFUSAL
        with pytest.raises(ValueError, match="under:src/ish/,docs/"):
            build_result_filter(Filters(under=given))

    @pytest.mark.parametrize("given", ["..", "../x", "a/../b", "/a/..", "src/,../x"])
    def test_a_step_up_is_refused(self, given: str) -> None:
        with pytest.raises(ValueError, match="directory inside the tree") as raised:
            parse_under(given)
        assert str(raised.value) == UNDER_OUTSIDE

    def test_a_name_with_two_dots_is_a_directory(self) -> None:
        assert parse_under("a..b/..c") == ("a..b/..c",)

    def test_a_pattern_in_one_path_of_a_list_is_refused(self) -> None:
        with pytest.raises(ValueError, match="takes a directory path"):
            parse_under("src/,(a|b)/")

    def test_a_relative_path_is_read_from_a_slash(self) -> None:
        keep = build_result_filter(Filters(under="src"))
        assert keep is not None
        assert keep(make_chunk("src/x.py"))
        assert keep(make_chunk("/src/x.py"))


class TestUnderPath:
    """Verify the longest start of a path that `under` takes."""

    def test_a_plain_path_is_whole(self) -> None:
        assert under_path("specs/docs/a.adoc") == "specs/docs/a.adoc"

    @pytest.mark.parametrize(
        ("path", "start"),
        [
            ("lib/a*b/x.cpp", "lib"),
            ("docs/a,b.md", "docs"),
            ("docs/^x/y.md", "docs"),
            ("docs/x$/y.md", "docs"),
            ("x|y/z.md", ""),
            ("docs/../y.md", "docs"),
        ],
    )
    def test_a_step_that_under_refuses_ends_the_path(self, path, start) -> None:
        assert under_path(path) == start
        parse_under(start)

    def test_a_literal_character_of_a_name_keeps_the_path(self) -> None:
        assert under_path("lib/c++/(old)/x.cpp") == "lib/c++/(old)/x.cpp"


class TestLabels:
    """Verify `label:` keeps a chunk of a source with the labels asked for."""

    LABELS = {
        "/s/fw": frozenset({"hwe", "specs"}),
        "/s/board": frozenset({"hwe"}),
        "/s/sys": frozenset({"sys", "specs"}),
    }

    def labels_of(self, path: Path) -> frozenset[str]:
        return next(
            (v for root, v in self.LABELS.items() if Path(root) in path.parents),
            frozenset(),
        )

    def kept(self, *groups: str) -> list[str]:
        keep = build_result_filter(Filters(label=groups), labels_of=self.labels_of)
        assert keep is not None
        paths = ["/s/fw/a.py", "/s/board/b.py", "/s/sys/c.py", "/home/d.py"]
        return [p for p in paths if keep(make_chunk(p))]

    def test_one_label(self) -> None:
        assert self.kept("hwe") == ["/s/fw/a.py", "/s/board/b.py"]

    def test_a_comma_takes_either_label(self) -> None:
        assert self.kept("hwe,sys") == ["/s/fw/a.py", "/s/board/b.py", "/s/sys/c.py"]

    def test_two_groups_take_both(self) -> None:
        assert self.kept("hwe", "specs") == ["/s/fw/a.py"]

    def test_a_file_with_no_source_has_no_label(self) -> None:
        assert "/home/d.py" not in self.kept("hwe,sys,specs")

    def test_without_labels_nothing_has_a_label(self) -> None:
        keep = build_result_filter(Filters(label=("hwe",)))
        assert keep is not None
        assert not keep(make_chunk("/s/fw/a.py"))


class TestLabelWords:
    """Verify the words of `label:` in a query and their tidy form."""

    def test_each_word_is_one_group(self) -> None:
        text, filters = parse_query("label:hwe,sys label:specs watchdog")
        assert text == "watchdog"
        assert filters == Filters(label=("hwe,sys", "specs"))

    def test_a_group_is_tidied(self) -> None:
        assert Filters(label=(" a, ,b,a ", "", "a,b")).label == ("a,b",)

    def test_a_label_narrows(self) -> None:
        assert Filters(label=("a",))
        assert not Filters(label=("",))

    def test_a_label_of_the_query_narrows_the_configured_one(self) -> None:
        merged = Filters(label=("a",)).or_else(Filters(label=("b",), type=("doc",)))
        assert merged.label == ("b", "a")
        assert Filters().or_else(Filters(label=("b",))).label == ("b",)

    def test_a_label_in_both_counts_once(self) -> None:
        assert Filters(label=("a",)).or_else(Filters(label=("a",))).label == ("a",)

    def test_the_groups_are_described(self) -> None:
        assert Filters(label=("a,b", "c")).describe() == "label: a,b and c"


class TestHiddenTypes:
    """A hidden type stays out of a search until a type filter names it.

    A tree of specifications held 3,137 chunks of register maps. Their
    rows share the words of the prose, so they filled the top of a search.
    """

    @staticmethod
    def _chunks() -> list[Chunk]:
        return [
            make_chunk("/p/src/a.py", "python"),
            make_chunk("/p/README.md", "markdown"),
        ]

    def test_a_hidden_type_is_left_out(self) -> None:
        keep = build_result_filter(Filters(), HOLDS, hidden=("doc",))
        assert keep is not None
        assert [c.path.name for c in self._chunks() if keep(c)] == ["a.py"]

    def test_a_type_filter_that_names_it_shows_it(self) -> None:
        keep = build_result_filter(Filters(type=("doc",)), HOLDS, hidden=("doc",))
        assert keep is not None
        assert [c.path.name for c in self._chunks() if keep(c)] == ["README.md"]

    def test_a_type_filter_shows_only_what_it_names(self) -> None:
        keep = build_result_filter(Filters(type=("code",)), HOLDS, hidden=("doc",))
        assert keep is not None
        assert [c.path.name for c in self._chunks() if keep(c)] == ["a.py"]


class TestTheTestOfAFile:
    """A filter that reads the path alone judges a whole file."""

    @pytest.mark.parametrize(
        "filters",
        [
            Filters(under="src/"),
            Filters(label=("ours",)),
            Filters(under="src/", label=("ours",), lang=("cpp",), type=("doc",)),
        ],
    )
    def test_under_and_label_judge_the_path(self, filters: Filters) -> None:
        keep = build_result_filter(
            filters,
            labels_of=lambda path: frozenset({"ours"} if "src" in path.parts else ()),
        )
        in_view = file_test(keep)
        assert in_view is not None
        assert in_view(Path("src/a.py"))
        assert not in_view(Path("docs/a.md"))

    def test_the_chunks_of_one_file_ask_for_its_labels_once(self) -> None:
        """A count with a label named the file of each of 54,007 chunks again."""
        asked: list[Path] = []

        def labels_of(path: Path) -> frozenset[str]:
            asked.append(path)
            return frozenset({"ours"})

        keep = build_result_filter(Filters(label=("ours",)), labels_of=labels_of)
        assert keep is not None
        chunks = [
            Chunk(Path(name), f"f{n}", "function", "python", "", n, n)
            for name in ("a.py", "b.py")
            for n in (1, 2, 3)
        ]
        assert all(keep(chunk) for chunk in chunks)
        assert asked == [Path("a.py"), Path("b.py")]

    @pytest.mark.parametrize(
        "filters", [Filters(lang=("cpp",)), Filters(type=("doc",)), Filters()]
    )
    def test_no_other_filter_judges_a_file(self, filters: Filters) -> None:
        """A type and a language belong to a chunk, so a store must walk."""
        assert file_test(build_result_filter(filters, hidden=("test",))) is None


class TestRefused:
    """One question for each front end that searches while a person types."""

    @pytest.mark.parametrize("query", ["under:/*", "alpha under:a|b", "under:../x"])
    def test_a_value_that_under_does_not_take_is_refused(self, query: str) -> None:
        _text, typed = parse_query(query)
        assert refused(typed)
        with pytest.raises(ValueError, match="'under' option"):
            build_result_filter(typed)

    @pytest.mark.parametrize(
        "query", ["", "alpha", "under:", "under:/src/", "lang:c type:doc label:x"]
    )
    def test_every_other_filter_is_taken(self, query: str) -> None:
        _text, typed = parse_query(query)
        assert not refused(typed)
        build_result_filter(typed)


class TestALabelLeftOut:
    """A person could narrow to a label, and could not say "everything except"."""

    HELD = {"new.md": "board", "old.md": "board old", "draft.md": "draft", "x.md": ""}

    def kept(self, *groups: str) -> set[str]:
        keep = build_result_filter(
            Filters(label=groups),
            labels_of=lambda path: frozenset(self.HELD[path.name].split()),
        )
        return {
            name for name in self.HELD if keep is None or keep(make_chunk(name, "doc"))
        }

    @pytest.mark.parametrize(
        ("groups", "kept"),
        [
            (("-old",), {"new.md", "draft.md", "x.md"}),
            (("-old,-draft",), {"new.md", "x.md"}),
            (("-old", "-draft"), {"new.md", "x.md"}),
            (("board,-old",), {"new.md"}),
            (("board", "-old"), {"new.md"}),
            (("-",), {"new.md", "old.md", "draft.md", "x.md"}),
        ],
    )
    def test_what_a_search_keeps(self, groups: tuple[str, ...], kept: set[str]) -> None:
        assert self.kept(*groups) == kept

    def test_without_labels_each_file_passes(self) -> None:
        keep = build_result_filter(Filters(label=("-old",)))
        assert keep is not None
        assert keep(make_chunk("a.py"))

    def test_a_store_asks_once_for_each_file(self) -> None:
        keep = build_result_filter(
            Filters(label=("-old",)), labels_of=lambda _path: frozenset({"x"})
        )
        test = file_test(keep)
        assert test is not None
        assert test(Path("a.py"))

    def test_the_words_of_a_query(self) -> None:
        text, filters = parse_query("label:board,-old watchdog label:-draft")
        assert text == "watchdog"
        assert filters == Filters(label=("board,-old", "-draft"))

    @pytest.mark.parametrize(
        "groups", [("-old",), ("board,-old", "-draft"), ("-old,-draft", "specs")]
    )
    def test_the_words_read_back_to_the_same_filters(
        self, groups: tuple[str, ...]
    ) -> None:
        filters = Filters(label=groups)
        assert parse_query(filters.words()) == ("", filters)

    @pytest.mark.parametrize("word", ["label:-", "label:-,", "label:,-", "label:-,-"])
    def test_a_half_typed_word_narrows_nothing(self, word: str) -> None:
        text, filters = parse_query(f"watchdog {word}")
        assert text == "watchdog"
        assert not filters
        assert not refused(filters)
        assert build_result_filter(filters) is None

    @pytest.mark.parametrize(
        ("query", "sent"),
        [
            ("watchdog", "watchdog"),
            ("watchdog label:-", "watchdog"),
            ("watchdog label:board label:-", "watchdog label:board"),
            ("watchdog label:board,-", "watchdog label:board"),
            ("label:- watchdog  mode", " watchdog  mode"),
            ("a label:- label:-old,, b", "a label:-old b"),
            # The space at the end says that the last word is whole.
            ("watchdog label:- ", "watchdog "),
            ("watchdog type:co label:-old ", "watchdog type:co label:-old "),
            ("type:- under:-/x lang:-", "type:- under:-/x lang:-"),
            # A query of filters alone keeps its words, so the refusal names them.
            ("label:-", "label:-"),
            (" label:- label:,", " label:- label:,"),
        ],
    )
    def test_the_query_for_a_server_names_each_label(
        self, query: str, sent: str
    ) -> None:
        assert with_named_labels(query) == sent

    @pytest.mark.parametrize(
        ("groups", "said"),
        [
            (("-old",), "label: not old"),
            (("board,-old",), "label: board and not old"),
            (("board,specs,-old",), "label: board,specs and not old"),
            (("-old,-draft",), "label: not old and not draft"),
            (("board", "-old"), "label: board and not old"),
            (("board,-old", "specs,-old"), "label: board and not old and specs"),
        ],
    )
    def test_the_line_for_a_person(self, groups: tuple[str, ...], said: str) -> None:
        assert Filters(label=groups).describe() == said


class TestUnderReachesATree:
    """A grep of one file here waited for the list of each tree on a server."""

    @pytest.mark.parametrize(
        ("under", "reached"),
        [
            ("", True),
            ("/", True),
            ("plant", True),
            ("plant/gen", True),
            ("src,plant/gen/a.inc", True),
            ("src", False),
            ("plants", False),
            ("plan", False),
        ],
    )
    def test_a_tree_is_reached_from_above_and_from_below(
        self, under: str, reached: bool
    ) -> None:
        assert under_reaches(under, ["/plant"]) is reached

    def test_a_named_place_in_the_tree_counts(self) -> None:
        assert under_reaches("valves", ["/plant", "/valves"])
