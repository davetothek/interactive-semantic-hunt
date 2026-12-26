"""Test the reading of the sources option."""

import pytest

from ish.application.named_sources import NamedSource, parse_sources, server_of


class TestParse:
    """Verify each entry gives a name, a URL, and a revision."""

    def test_an_entry_with_and_without_a_revision(self) -> None:
        assert parse_sources(
            [
                "specs=svn+https://svn.example.invalid/hw/trunk=48211",
                " fw = https://x/fw.git ",
            ]
        ) == (
            NamedSource("specs", "svn+https://svn.example.invalid/hw/trunk", "48211"),
            NamedSource("fw", "https://x/fw.git"),
        )

    def test_a_link_comes_last_and_may_hold_the_separator(self) -> None:
        assert parse_sources(
            ["fw=https://x/fw.git=main=https://web/browse/{path}?at=main#{start}"]
        ) == (
            NamedSource(
                "fw",
                "https://x/fw.git",
                "main",
                "https://web/browse/{path}?at=main#{start}",
            ),
        )

    @pytest.mark.parametrize(
        "entry",
        [
            "=https://x",
            "../up=https://x",
            ".hidden=https://x",
            "hwe/.hidden=https://x",
            "hwe//specs=https://x",
            "/hwe=https://x",
            "hwe/=https://x",
        ],
    )
    def test_a_name_that_cannot_name_a_directory_fails(self, entry: str) -> None:
        with pytest.raises(ValueError, match="no usable name"):
            parse_sources([entry])

    def test_a_url_with_no_scheme_fails(self) -> None:
        with pytest.raises(ValueError, match="no URL with a scheme"):
            parse_sources(["specs=svn.example.invalid/hw"])

    def test_a_name_used_twice_fails(self) -> None:
        with pytest.raises(ValueError, match="names 'a' twice"):
            parse_sources(["a=https://x/one.git", "a=https://x/two.git"])

    def test_a_name_puts_a_tree_in_a_folder(self) -> None:
        trees = parse_sources(["hwe/fw=https://x/fw.git", "hwe/specs=svn://x/hw"])
        assert [tree.name for tree in trees] == ["hwe/fw", "hwe/specs"]

    @pytest.mark.parametrize(
        "entries",
        [
            ["hwe=https://x/a.git", "hwe/fw=https://x/b.git"],
            ["hwe/fw=https://x/b.git", "hwe=https://x/a.git"],
        ],
    )
    def test_a_tree_inside_another_tree_fails(self, entries) -> None:
        with pytest.raises(ValueError, match="'hwe/fw' inside the source 'hwe'"):
            parse_sources(entries)

    def test_a_name_that_only_starts_alike_is_another_tree(self) -> None:
        trees = parse_sources(["hwe=https://x/a.git", "hwe-fw=https://x/b.git"])
        assert len(trees) == 2


class TestKind:
    """Verify the scheme of a URL names the server and the address its client reads."""

    @pytest.mark.parametrize(
        ("url", "kind", "address"),
        [
            ("svn://svn.example.invalid/hw", "svn", "svn://svn.example.invalid/hw"),
            ("svn+ssh://host/hw", "svn", "svn+ssh://host/hw"),
            ("svn+https://host/hw", "svn", "https://host/hw"),
            ("SVN+file:///srv/repo", "svn", "file:///srv/repo"),
            ("https://host/fw.git", "git", "https://host/fw.git"),
            ("git+https://host/fw", "git", "https://host/fw"),
            ("git+ssh://host/fw", "git", "git+ssh://host/fw"),
        ],
    )
    def test_the_scheme_decides(self, url: str, kind: str, address: str) -> None:
        tree = NamedSource("t", url)
        assert (tree.kind, tree.address) == (kind, address)


class TestAKindOfAnExtension:
    """Verify the scheme of a URL also names a kind that an extension gives."""

    KINDS = frozenset({"wiki", "a.b-c"})

    @pytest.mark.parametrize(
        ("url", "kind", "address"),
        [
            ("wiki://host/hw", "wiki", "wiki://host/hw"),
            ("wiki+https://host/hw", "wiki", "https://host/hw"),
            ("WIKI+https://host/hw", "wiki", "https://host/hw"),
            ("wiki+ssh://host/hw", "wiki", "ssh://host/hw"),
            ("wiki+x+y://host/hw", "wiki", "x+y://host/hw"),
            ("a.b-c://host/hw", "a.b-c", "a.b-c://host/hw"),
            ("svn+https://host/hw", "svn", "https://host/hw"),
            ("svn+ssh://host/hw", "svn", "svn+ssh://host/hw"),
            ("https://host/wiki", "git", "https://host/wiki"),
            ("wikis://host/hw", "git", "wikis://host/hw"),
        ],
    )
    def test_the_scheme_decides(self, url: str, kind: str, address: str) -> None:
        assert server_of(url, self.KINDS) == (kind, address)
        (tree,) = parse_sources([f"t={url}"], self.KINDS)
        assert (tree.kind, tree.address) == (kind, address)

    @pytest.mark.parametrize("kinds", [(), KINDS])
    def test_a_prefix_that_names_no_kind_fails(self, kinds) -> None:
        with pytest.raises(ValueError, match="'extensions' option") as raised:
            parse_sources(["t=other+https://me:secret@host/hw"], kinds)
        assert "'other+'" in str(raised.value)
        assert "secret" not in str(raised.value)

    def test_a_caller_that_reads_names_alone_checks_no_prefix(self) -> None:
        (tree,) = parse_sources(["t:hw=wiki+https://host/hw"])
        assert (tree.name, tree.labels) == ("t", ("hw",))


class TestAPath:
    """Verify an entry that gives a directory in place of a URL."""

    def test_a_whole_path_is_a_place(self) -> None:
        (source,) = parse_sources(["hwe/local=/srv/hw/local"])
        assert source == NamedSource("hwe/local", path="/srv/hw/local")
        assert not source.url

    def test_a_home_path_is_expanded(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        (source,) = parse_sources(["notes=~/notes"])
        assert source.path == str(tmp_path / "notes")

    @pytest.mark.parametrize("where", ["relative/dir", "", "./here"])
    def test_a_value_that_is_no_url_and_no_whole_path_fails(self, where) -> None:
        with pytest.raises(ValueError, match="no whole path"):
            parse_sources([f"x={where}"])

    @pytest.mark.parametrize("where", ["~nosuchuser/fw", "~nosuchuser"])
    def test_a_home_directory_that_does_not_exist_fails(self, where) -> None:
        with pytest.raises(ValueError, match="'sources' option entry 'x'") as caught:
            parse_sources([f"x={where}"])
        assert "no such home directory" in str(caught.value)
        assert "nosuchuser" not in str(caught.value)

    @pytest.mark.parametrize("where", ["/srv/a\0b", "~a\0b/c", "~/a\0b"])
    def test_a_path_with_a_null_character_fails(self, where) -> None:
        with pytest.raises(ValueError, match="'sources' option entry 'x'") as caught:
            parse_sources([f"x={where}"])
        assert "a null character" in str(caught.value)

    @pytest.mark.parametrize("entry", ["x=/srv/a=7", "x=/srv/a==https://web/{path}"])
    def test_a_path_takes_no_revision_and_no_link(self, entry) -> None:
        with pytest.raises(ValueError, match="Only a source with a URL"):
            parse_sources([entry])

    def test_a_path_cannot_sit_inside_a_name_of_a_url(self) -> None:
        with pytest.raises(ValueError, match="inside the source 'hwe'"):
            parse_sources(["hwe=https://x/a.git", "hwe/local=/srv/a"])


class TestAnErrorShowsNoPassword:
    """An error quoted the entry as the configuration has it."""

    @pytest.mark.parametrize(
        ("entry", "shown"),
        [
            ("my fw=https://me:hunter2@x/fw.git", "my fw=https://x/fw.git"),
            ("=https://me:hunter2@x/fw.git", "=https://x/fw.git"),
            ("https://me:hunter2@x/fw.git", "https://x/fw.git"),
            ("https://me:hunter2,a@x/fw.git=main", "https://x/fw.git=main"),
            ("https://me:hunter2=a@x/fw.git", "https://x/fw.git"),
            ("https://x/fw.git?token=hunter2", "https://x/fw.git"),
            ("fw:https://me:hunter2@x/fw.git", "fw:https://x/fw.git"),
            ("a b=https://x/a.git=main=https://x/{path}?t=hunter2", "a b=https://x/"),
        ],
    )
    def test_an_entry_with_no_usable_name(self, entry: str, shown: str) -> None:
        with pytest.raises(ValueError, match="no usable name") as caught:
            parse_sources([entry])
        assert "hunter2" not in str(caught.value)
        assert shown in str(caught.value)

    @pytest.mark.parametrize(
        ("entry", "reason"),
        [
            ("fw=me:hunter2@x/fw.git", "no URL with a scheme"),
            ("fw=https:/me:hunter2@x/fw.git", "no URL with a scheme"),
            ("fw=me:hunter2=a@x/fw.git", "no URL with a scheme"),
            ("fw:me:hunter2@x/fw.git", "not one word"),
            ("fw:me:hunter2,b@x/fw.git", "not one word"),
            ("me:hunter2@x/fw.git", "not one word"),
        ],
    )
    def test_a_value_that_reads_as_no_url(self, entry: str, reason: str) -> None:
        with pytest.raises(ValueError, match=reason) as caught:
            parse_sources([entry])
        assert "hunter2" not in str(caught.value)
        assert repr(entry.partition("=")[0].partition(":")[0]) in str(caught.value)


class TestLabels:
    """Verify the labels an entry gives after its name."""

    def test_labels_follow_the_name(self) -> None:
        (source,) = parse_sources(["hwe/fw:hwe,specs=https://x/fw.git=main"])
        assert source.name == "hwe/fw"
        assert source.labels == ("hwe", "specs")
        assert source.revision == "main"

    def test_a_place_takes_labels(self) -> None:
        (source,) = parse_sources(["local:hwe=/srv/local"])
        assert source == NamedSource("local", path="/srv/local", labels=("hwe",))

    def test_each_label_is_kept_once(self) -> None:
        (source,) = parse_sources(["fw:a, b,a,=https://x/fw.git"])
        assert source.labels == ("a", "b")

    def test_no_labels_is_none(self) -> None:
        (source,) = parse_sources(["fw=https://x/fw.git"])
        assert source.labels == ()

    @pytest.mark.parametrize("label", ["two words", ".hidden", "a/b"])
    def test_a_label_that_is_not_one_word_fails(self, label: str) -> None:
        with pytest.raises(ValueError, match="not one word"):
            parse_sources([f"fw:{label}=https://x/fw.git"])
