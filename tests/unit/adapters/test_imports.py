"""Test that an adapter imports only the domain, the ports, and other adapters.

An adapter implements a port. It may not reach a use case, an
interface, or the composition root, and it gets a directory of the
user from ``bootstrap.py`` as an argument, not from ``ish.paths``.
"""

from tests.unit.imports import SRC, imported, module_name, violations


def test_an_adapter_imports_no_layer_above_its_port() -> None:
    found = violations(
        "ish.adapters",
        forbidden=(
            "ish.application",
            "ish.interfaces",
            "ish.bootstrap",
            "ish.settings",
            "ish.paths",
            "ish.runtime",
        ),
        allowed=("ish.application.ports",),
    )
    assert found == []


# An adapter that implements a second port, by module, with the port.
# The catalog reads the identity that each index records, through the
# SQLite store of its package, so it lives beside that store.
SECOND_PORTS = {
    "ish.adapters.vector_store._catalog": "ish.application.ports.index_catalog",
}

# An adapter that is given an implementation of another port, by module, with the port.
GIVEN_PORTS = {
    "ish.adapters.daemon.mcp": "ish.application.ports.channel",
}


def test_an_adapter_package_imports_only_its_own_port() -> None:
    found = []
    for path in sorted((SRC / "adapters").rglob("*.py")):
        module = module_name(path)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        parts = module.split(".")
        own = f"ish.application.ports.{parts[2]}" if len(parts) > 2 else None
        allowed = {own, SECOND_PORTS.get(module), GIVEN_PORTS.get(module)}
        for name in imported(path.read_text(encoding="utf-8"), package):
            if not name.startswith("ish.application.ports."):
                continue
            port = ".".join(name.split(".")[:4])
            if port not in allowed:
                found.append(f"{module} imports {name}")
    assert found == []
