"""Link a chunk of a tree on a server to the web page that shows its file.

A tree on a server has a root on this machine that stays empty, so a
link to a file under it opens nothing. Link to the page of the file on
the host instead. A ``[[sources]]`` entry can give the page as a template,
and ``page_template()`` writes one for the hosts it knows from the URL.
A template holds ``{path}``, the path of the file in the tree, or
``{number}``, the digits in round brackets at the end of its name. It may
hold ``{start}`` and ``{end}``, the first and last line of the chunk.
"""

import re
import urllib.parse
from collections.abc import Collection, Mapping
from pathlib import Path

from ish.adapters.link.file_uri import DOCUMENT
from ish.application.ports.link import LinkResolver
from ish.domain.chunk import Chunk

_COMMIT_ID = re.compile(r"[0-9a-f]{40}")
# The number at the end of a file name with no suffix, as in ``Notes (12345)``.
_NUMBER = re.compile(r"\(([0-9]+)\)\Z")


def page_template(url: str, kind: str, revision: str = "") -> str:
    """Return the template of the page of a file of the tree at *url*, or "".

    *kind* is ``svn``, ``git``, ``confluence``, or the kind of an extension,
    whose pages this function does not know. Subversion over HTTP shows a
    file at its own URL. A page of a Confluence wiki has its number in its
    address, below the text before ``/spaces/``. For git, know GitHub, GitLab,
    Bitbucket, Gerrit with Gitiles, and Gitea or Forgejo, by the name of the
    host. Return "" for a host this function does not know, and for a Gitea or
    Forgejo tree with no revision, whose default branch a URL cannot name.
    """
    if kind not in ("svn", "git", "confluence"):
        return ""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return ""
    if kind == "svn":
        peg = f"?p={revision}" if revision.isdigit() else ""
        return f"{url.rstrip('/')}/{{path}}{peg}"
    host = parts.netloc.rpartition("@")[2]
    if kind == "confluence":
        context, spaces, _tree = parts.path.partition("/spaces/")
        page = "/pages/viewpage.action?pageId={number}"
        return f"{parts.scheme}://{host}{context}{page}" if spaces else ""
    name = host.lower()
    repository = parts.path.rstrip("/").removesuffix(".git")
    site = f"{parts.scheme}://{host}"
    ref = urllib.parse.quote(revision or "HEAD", safe="/")
    if "github" in name:
        return f"{site}{repository}/blob/{ref}/{{path}}#L{{start}}-L{{end}}"
    if "gitlab" in name:
        return f"{site}{repository}/-/blob/{ref}/{{path}}#L{{start}}-{{end}}"
    if name == "bitbucket.org":
        return f"{site}{repository}/src/{ref}/{{path}}#lines-{{start}}:{{end}}"
    if "bitbucket" in name and "/scm/" in repository:
        context, _, rest = repository.partition("/scm/")
        project, _, repo = rest.partition("/")
        at = f"?at={urllib.parse.quote(revision, safe='')}" if revision else ""
        return (
            f"{site}{context}/projects/{project}/repos/{repo}/browse/{{path}}"
            f"{at}#{{start}}-{{end}}"
        )
    if name.endswith("googlesource.com"):
        return f"{site}{repository}/+/{ref}/{{path}}#{{start}}"
    if "gerrit" in name:
        repo = repository.removeprefix("/a")
        return f"{site}/plugins/gitiles{repo}/+/{ref}/{{path}}#{{start}}"
    if "gitea" in name or "forgejo" in name or name == "codeberg.org":
        if not revision:
            return ""
        place = "commit" if _COMMIT_ID.fullmatch(revision) else "branch"
        return f"{site}{repository}/src/{place}/{ref}/{{path}}#L{{start}}-L{{end}}"
    return ""


class TreePage:
    """Link a chunk under the root of a tree to its page, and others as before."""

    def __init__(
        self,
        templates: Mapping[Path, str],
        other: LinkResolver,
        documents: Collection[str] = frozenset(),
    ) -> None:
        """Link a chunk under each root to the page its template gives.

        A root with an empty template has no page, and its chunks get no
        link. Link every other chunk through *other*. *documents* names
        each language whose parser reads a document that is not text.
        """
        self._templates = dict(templates)
        self._other = other
        self._documents = documents

    def link(self, chunk: Chunk) -> str:
        for root, template in self._templates.items():
            if root in chunk.path.parents:
                relative = chunk.path.relative_to(root)
                return _filled(template, relative, chunk, self._documents)
        return self._other.link(chunk)


def _filled(
    template: str, relative: Path, chunk: Chunk, documents: Collection[str]
) -> str:
    """Return *template* with the path, the number, and the lines of *chunk*.

    Return "" when the template asks for a number and the file name ends with
    none. A chunk of a document, such as a slide or a PDF read as one chunk,
    links to the page and ``DOCUMENT``, because a line anchor would
    point at the wrong place.
    """
    number = _NUMBER.search(relative.stem)
    if number is None and "{number}" in template:
        return ""
    place = chunk.location.to_dict()
    if chunk.is_document(documents):
        template = f"{template.partition('#')[0]}#{DOCUMENT}"
    return (
        template.replace("{path}", urllib.parse.quote(relative.as_posix()))
        .replace("{number}", number[1] if number else "")
        .replace("{start}", str(place.get("start", "")))
        .replace("{end}", str(place.get("end", "")))
    )
