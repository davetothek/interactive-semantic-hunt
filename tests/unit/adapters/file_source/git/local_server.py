"""A git server on this machine: git upload-pack, as git http-backend runs it.

Each request runs ``git upload-pack --stateless-rpc`` with version 2 of
the protocol, so a test reads the answers a real server gives, with no
network.
"""

import os
import subprocess
from pathlib import Path


class Repository:
    """A repository a test writes commits to, with git itself."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=self.path, capture_output=True, check=True
        )
        return done.stdout.decode().strip()

    def write(self, name: str, text: str) -> None:
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self, message: str = "change") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


class LocalServer:
    """Answer each request of a GitSource from a repository, and record it."""

    def __init__(self, repository: Repository, *, partial: bool = True) -> None:
        self.repository = repository
        self.partial = partial
        self.requests: list[str] = []

    def __call__(self, path: str, body: bytes | None, limit: int) -> bytes:
        self.requests.append(path if body is None else _command(body))
        options = ["-c", "uploadpack.allowAnySHA1InWant=true"]
        if self.partial:
            options += ["-c", "uploadpack.allowFilter=true"]
        args = ["git", *options, "upload-pack", "--stateless-rpc"]
        if body is None:
            args.append("--advertise-refs")
        done = subprocess.run(
            [*args, str(self.repository.path)],
            input=body,
            capture_output=True,
            env={**os.environ, "GIT_PROTOCOL": "version=2"},
            check=True,
        )
        return done.stdout


def _command(body: bytes) -> str:
    """Return the command a request body names, such as ``fetch``."""
    return body[4:].split(b"\n", 1)[0].decode().removeprefix("command=")
