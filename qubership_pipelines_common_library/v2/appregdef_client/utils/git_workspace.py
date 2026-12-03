import logging
import os
import shutil
import stat
import sys
import tempfile

from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import git

from git.remote import PushInfo

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import GitOperationError

_PUSH_ERROR_FLAGS = PushInfo.ERROR | PushInfo.REJECTED | PushInfo.REMOTE_REJECTED | PushInfo.REMOTE_FAILURE
_PUSH_UPDATED_FLAGS = PushInfo.NEW_HEAD | PushInfo.FORCED_UPDATE | PushInfo.FAST_FORWARD

logger = logging.getLogger(__name__)


class GitWorkspace:
    """A shallow checkout of a definitions repository, with commit and push operations.

    The workspace owns its clone directory when it created one; otherwise the caller's directory
    stays in place after :meth:`close`.
    """

    DEFAULT_PUSH_RETRIES = 3

    def __init__(self, repo: git.Repo, branch: str, author: git.Actor,
                 remote: str = "origin", owns_workdir: bool = False,
                 git_auth: dict = None, origin_url: str = None):
        self.repo = repo
        self.branch = branch
        self.author = author
        self.remote = remote
        self._owns_workdir = owns_workdir
        self._git_auth = git_auth
        self._origin_url = origin_url or repo.remote(name=remote).url

    @property
    def path(self) -> Path:
        return Path(self.repo.working_tree_dir)

    @classmethod
    def clone(cls, git_url: str, branch: str = "main", workdir: str | Path = None,
              git_auth: dict = None, author: tuple[str, str] = None,
              remote: str = "origin") -> "GitWorkspace":
        """Clone the definitions repository at one branch and return a workspace over the clone."""
        owns_workdir = workdir is None
        target = Path(tempfile.mkdtemp(prefix="appregdef-storage-")) if owns_workdir else Path(workdir)
        if target.exists() and any(target.iterdir()):
            raise GitOperationError(f"Clone directory '{target}' is not empty")
        try:
            repo = git.Repo.clone_from(_with_auth(git_url, git_auth), target, depth=1, branch=branch, single_branch=True)
        except git.GitCommandError as error:
            if owns_workdir:
                _remove_tree(target)
            raise GitOperationError(f"Cannot clone repository at ref '{branch}' (git exited with code {error.status})") from None
        except Exception:
            if owns_workdir:
                _remove_tree(target)
            raise
        if git_auth:
            repo.remote(name=remote).set_url(git_url)
        return cls(repo, branch, _resolve_actor(repo, author), remote=remote, owns_workdir=owns_workdir, git_auth=git_auth, origin_url=git_url)

    def commit_and_push(self, paths: list[str | Path], message: str) -> None:
        """Stage the given files, commit them, and push with a fetch-rebase retry.

        The push retries after a non-fast-forward; a rebase conflict aborts and raises :class:`GitOperationError`.
        """
        relative_paths = [self._relative(path) for path in paths]
        if relative_paths:
            self.repo.git.add("-A", "--", *relative_paths)
        committed = bool(self.repo.index.diff("HEAD"))
        if committed:
            self.repo.index.commit(message, author=self.author, committer=self.author)
        pushed = self._push_with_rebase()
        if committed and pushed:
            logger.info("Pushed commit '%s' to '%s/%s'", message, self.remote, self.branch)
        elif committed:
            logger.info("Committed '%s'; '%s/%s' is already up to date", message, self.remote, self.branch)
        elif pushed:
            logger.info("Pushed existing commit(s) to '%s/%s'", self.remote, self.branch)
        else:
            logger.info("Nothing to commit or push for %s", ", ".join(relative_paths))

    def close(self) -> None:
        """Remove the clone when this workspace created it."""
        if self._owns_workdir:
            _remove_tree(self.path)

    def _push_with_rebase(self) -> bool:
        last_detail = None
        for attempt in range(1, self.DEFAULT_PUSH_RETRIES + 1):
            try:
                with self._remote() as remote:
                    push_infos = remote.push(refspec=f"{self.branch}:{self.branch}")
            except git.GitCommandError as error:
                last_detail = f"git exited with code {error.status}"
            else:
                error_flags = _push_error_flags(push_infos)
                if error_flags is None:
                    return _push_updated(push_infos)
                last_detail = f"git reported push flags {error_flags}"
            if attempt == self.DEFAULT_PUSH_RETRIES:
                break
            self._rebase_on_remote()
        raise GitOperationError(
            f"Git push to '{self.remote}' branch '{self.branch}' failed after "
            f"{self.DEFAULT_PUSH_RETRIES} attempts ({last_detail})"
        )

    def _rebase_on_remote(self) -> None:
        try:
            with self._remote():
                self.repo.git.fetch(self.remote)
        except git.GitCommandError:
            raise GitOperationError(f"Cannot fetch '{self.remote}' before a push retry") from None
        try:
            self.repo.git.rebase(f"{self.remote}/{self.branch}")
        except git.GitCommandError:
            try:
                self.repo.git.rebase("--abort")
            except git.GitCommandError:
                pass
            raise GitOperationError(f"Git rebase onto '{self.remote}/{self.branch}' failed: the change conflicts with another writer") from None

    @contextmanager
    def _remote(self):
        remote = self.repo.remote(name=self.remote)
        if not self._git_auth:
            yield remote
            return
        sanitized_url = remote.url
        remote.set_url(_with_auth(self._origin_url, self._git_auth))
        try:
            yield remote
        finally:
            remote.set_url(sanitized_url)

    def _relative(self, path: str | Path) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.path.resolve()))
        except ValueError:
            raise GitOperationError(f"Path '{path}' is outside the repo") from None


def _push_flags(push_infos):
    return (int(info.flags) for info in push_infos or [])


def _push_error_flags(push_infos) -> int | None:
    return next((flags for flags in _push_flags(push_infos) if flags & _PUSH_ERROR_FLAGS), None)


def _push_updated(push_infos) -> bool:
    return any(flags & _PUSH_UPDATED_FLAGS for flags in _push_flags(push_infos))


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    def force_writable(func, target, error):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=force_writable)
    else:
        shutil.rmtree(path, onerror=force_writable)


def _resolve_actor(repo: git.Repo, author: tuple[str, str] = None) -> git.Actor:
    if author:
        return git.Actor(name=author[0], email=author[1])
    config = repo.config_reader()
    name = config.get_value("user", "name", default=None)
    email = config.get_value("user", "email", default=None)
    if name and email:
        return git.Actor(name=name, email=email)
    return git.Actor(name="appregdef-client", email="appregdef-client@localhost")


def _with_auth(git_url: str, git_auth: dict = None) -> str:
    if not git_auth:
        return git_url
    username = git_auth.get("username")
    password = git_auth.get("password")
    if not username or password is None:
        raise GitOperationError("git_auth must provide 'username' and 'password'")
    parts = urlsplit(git_url)
    if parts.scheme not in ("http", "https"):
        raise GitOperationError("git_auth supports only http(s) URLs; configure SSH credentials in the environment")
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{quote(str(username), safe='')}:{quote(str(password), safe='')}@{host}"
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
