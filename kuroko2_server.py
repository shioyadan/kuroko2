#!/usr/bin/env python3
"""Serve the single HTML app and bridge its Overleaf requests to local Git."""

import argparse
from contextlib import contextmanager, nullcontext, suppress
import errno
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit


MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024
GIT_TIMEOUT_SECONDS = 120
API_VERSION = "kuroko-overleaf-v2"
FILE_MODES = ("100644", "100755")
DIRECTORY_MODE = "040000"


def redact_debug(text):
    """Mask credential-bearing URLs/fields before writing bounded terminal logs."""
    text = re.sub(r"(?i)(https?://[^\s'\"?#]+)[?#][^\s'\"]*", r"\1?[redacted]", text)
    text = re.sub(r"(?i)(https?://)([^\s/?#]*@)",
                  lambda match: match[1] + ("git@" if match[2] == "git@" else "[redacted]@"), text)
    text = re.sub(r"(?im)^.*(?:authorization|cookie|password|passwd|token|secret|extraheader)\s*[:=].*$",
                  "[redacted credential field]", text)
    text = re.sub(r"\b(?:olp_|gh[pousr]_|glpat-)[A-Za-z0-9_-]+", "[redacted]", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", lambda match: f"\\x{ord(match[0]):02x}", text)
    return text[:6000] + ("\n[truncated]" if len(text) > 6000 else "")


def debug_log(text):
    if os.environ.get("KUROKO_DEBUG") == "1":
        for line in redact_debug(text).splitlines():
            print("[kuroko git] " + line, file=sys.stderr, flush=True)


def debug_result(stdout, stderr, returncode, started, outcome=""):
    if os.environ.get("KUROKO_DEBUG") != "1":
        return
    debug_log(f"result: exit={returncode}, elapsed={time.monotonic() - started:.2f}s {outcome}".rstrip())
    # Only object IDs are displayed verbatim. Config values, tree listings and
    # PDF bytes can contain private data, and are represented by their size.
    if re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\n?", stdout):
        debug_log("stdout: " + stdout.decode("ascii").strip())
    else:
        debug_log(f"stdout: {len(stdout)} bytes" + (" (contents omitted)" if stdout else ""))
    if stderr:
        debug_log("stderr:\n" + stderr.decode("utf-8", "replace"))


class BridgeError(Exception):
    def __init__(self, message, code="invalid_request", status=400):
        super().__init__(message)
        self.code = code
        self.status = status


class GitFailure(BridgeError):
    """Translate Git's stderr into a safe, actionable API error."""

    def __init__(self, stderr):
        text = stderr.decode("utf-8", "replace").lower()
        if any(term in text for term in (
            "authentication failed", "could not read username", "could not read password",
            "authentication required", "error: 401", "http 401",
        )):
            super().__init__("Git could not authenticate. Enter an Overleaf Git authentication token and reconnect.",
                             "authentication", 502)
        elif any(term in text for term in (
            "access denied", "not authorized", "repository not found", "error: 403", "http 403",
        )):
            super().__init__("Check the project URL and your Overleaf Git access.", "project_access", 502)
        else:
            super().__init__("Git could not complete the request. Check the connection and project access, then refresh.",
                             "git_error", 502)


class TokenCache:
    """One launcher-owned Git cache daemon. Only its socket lives on disk."""

    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="kuroko2-git-")
        self.socket = os.path.join(self.directory.name, "socket")
        self.options = ["--timeout=28800", "--socket=" + self.socket]

    @staticmethod
    def environment():
        # Isolate browser credentials from inherited helpers, tracing, URL
        # rewrites and TLS overrides. URL-only connections keep normal settings.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "SSH_ASKPASS"}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https")
        return env

    def _command(self, action, data=b""):
        subprocess.run(
            ["git", "credential-cache", *self.options, action], cwd=self.directory.name,
            env=self.environment(), input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=True,
        )

    def store(self, token):
        try:
            self._command("store", b"protocol=https\nhost=git.overleaf.com\nusername=git\npassword="
                          + token.encode("ascii") + b"\n\n")
        except (OSError, subprocess.SubprocessError):
            raise BridgeError("Could not start Git's in-memory credential cache. Check your Git installation.",
                              "cache_error", 500) from None

    def close(self):
        try:
            self._command("exit")
        except (OSError, subprocess.SubprocessError):
            debug_log("Could not stop the private credential cache.")
        finally:
            self.directory.cleanup()


class OverleafBridge:
    """One connected project, backed by reusable private bare clones in temp storage."""

    def __init__(self, cache_root=None):
        self.session = secrets.token_hex(32)
        self._credentials = None
        self._operation_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._active = None
        self._cancelled = threading.Event()
        self._process = None
        self._cache_root = Path(cache_root) if cache_root is not None else (
            Path(tempfile.gettempdir()) / f"kuroko2-overleaf-cache-{os.getuid()}"
        )
        self._clear_connection()

    @staticmethod
    def validate_url(url):
        if not isinstance(url, str):
            raise BridgeError("Enter the project's Overleaf Git URL.")
        # Match the entire URL rather than allowing URL-parser normalization.
        match = re.fullmatch(r"https://(?:git@)?git\.overleaf\.com/([0-9a-fA-F]{24})/?", url.strip())
        if not match:
            raise BridgeError(
                "Use https://git@git.overleaf.com/<project ID>, without a password or token.",
                "invalid_url",
            )
        return "https://git@git.overleaf.com/" + match.group(1).lower()

    @staticmethod
    def validate_path(path):
        if not isinstance(path, str) or len(path) > 1024:
            raise BridgeError("Choose a PDF path within the project.", "invalid_path")
        parts = path.split("/")
        if (
            not path.lower().endswith(".pdf")
            or any(part in ("", ".", "..") or part.lower() == ".git" for part in parts)
            or re.search(r"[\\:\x00-\x1f\x7f\ud800-\udfff]", path)
        ):
            raise BridgeError("Use a relative PDF path, such as figures/figure.pdf.", "invalid_path")
        return path

    @staticmethod
    def _validate_operation(operation):
        if not isinstance(operation, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", operation):
            raise BridgeError("Invalid operation identifier.")
        return operation

    def snapshot(self, **extra):
        with self._state_lock:
            return {
                "api": API_VERSION, "url": self._url,
                "files": [file.copy() for file in self._files.values()],
                "folders": self._folders.copy(), **extra,
            }

    @contextmanager
    def _operation(self, operation, repository=False):
        operation = self._validate_operation(operation or secrets.token_hex(16))
        if not self._operation_lock.acquire(blocking=False):
            raise BridgeError("Another Overleaf operation is running.", "busy", 409)
        with self._state_lock:
            self._active = operation
            self._cancelled.clear()
        try:
            if repository and self._repo is None:
                raise BridgeError("Connect to an Overleaf project first.", "not_connected", 409)
            with self._lock_cache(self._url) if repository else nullcontext():
                yield
        except GitFailure as error:
            if error.code == "authentication":
                self._clear_token()
            raise
        finally:
            with self._state_lock:
                self._active = None
            self._operation_lock.release()

    @staticmethod
    def _private_directory(directory):
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            info = directory.lstat()
        except OSError:
            raise BridgeError("Cannot open the local Overleaf cache. Check temporary storage and its permissions.", "cache_error", 500) from None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise BridgeError("The local Overleaf cache must be a private directory owned by this user.", "cache_error", 500)

    @contextmanager
    def _lock_cache(self, url):
        """Serialize access to this project's clone across launcher processes."""
        self._private_directory(self._cache_root)
        directory = self._cache_root / hashlib.sha256(url.encode("utf-8")).hexdigest()
        self._private_directory(directory)
        try:
            descriptor = os.open(directory / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise BridgeError("Cannot open the local Overleaf cache lock. Check temporary storage and its permissions.", "cache_error", 500) from None
        with os.fdopen(descriptor, "a+b") as lock:
            info = os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise BridgeError("The local Overleaf cache lock is not a private file.", "cache_error", 500)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BridgeError("This project is busy in another kuroko 2 window. Try again shortly.", "busy", 409) from None
            self._check_cancelled()
            yield directory / "project.git"  # Closing the file releases the lock.

    def _clear_token(self):
        if self._credentials:
            self._credentials.close()
            self._credentials = None

    def _check_cancelled(self):
        if self._cancelled.is_set():
            raise BridgeError("Overleaf operation cancelled.", "cancelled", 409)

    @staticmethod
    def _stop_process(process):
        # A helper can keep pipes open after Git itself exits.
        if process is not None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)

    def cancel(self, operation):
        self._validate_operation(operation)
        with self._state_lock:
            matches = self._active == operation
            if matches:
                self._cancelled.set()
                self._stop_process(self._process)
        return {"cancelled": matches}

    def _git(self, *args, repo=None, data=None, env_extra=None):
        credentials = self._credentials if args[0] in ("clone", "fetch", "push", "credential") else None
        cwd = repo or self._repo or Path.cwd()
        command = [
            "git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never",
            "-c", "http.followRedirects=false",
            # Keep Git's automatic maintenance inside the per-project lock.
            "-c", "gc.autoDetach=false", "-c", "maintenance.autoDetach=false",
        ]
        if credentials:
            env = credentials.environment()
            command += [
                "-c", "credential.helper=", "-c", "core.askPass=",
                "-c", "credential.https://git.overleaf.com.helper=cache " + shlex.join(credentials.options),
            ]
        else:
            env = os.environ.copy()
            for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                         "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR"):
                env.pop(name, None)
        env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", LC_ALL="C")
        env.update(env_extra or {})
        command += ["-C", str(cwd), *args]
        debug_log("cwd: " + str(cwd))
        debug_log("$ " + shlex.join(command))
        debug_log("auth: GIT_TERMINAL_PROMPT=0, GCM_INTERACTIVE=Never, "
                  + ", ".join(name + ("=set (inherited)" if env.get(name) else "=not set")
                              for name in ("GIT_ASKPASS", "SSH_ASKPASS")))
        if data is not None:
            debug_log(f"stdin: {len(data)} bytes (contents omitted)")
        return self._run_git(command, env, data, hide_stderr=credentials is not None)

    def _run_git(self, command, env, data, *, hide_stderr):
        started = time.monotonic()
        with self._state_lock:
            self._check_cancelled()
            try:
                self._process = process = subprocess.Popen(
                    command, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True,
                )
            except FileNotFoundError:
                debug_log("result: Git executable was not found")
                raise BridgeError("Git is not installed in the environment running kuroko2.sh.", "git_missing", 503) from None
        timed_out = False
        try:
            stdout, stderr = process.communicate(data, timeout=GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._stop_process(process)
            stdout, stderr = process.communicate()
        finally:
            with self._state_lock:
                self._process = None
        # An upstream error can echo arbitrary input, including a credential.
        outcome = "timed out" if timed_out else "cancelled" if self._cancelled.is_set() else ""
        debug_result(stdout, b"" if hide_stderr else stderr, process.returncode, started, outcome)
        if timed_out:
            raise BridgeError("Git timed out. Check the connection and try again.", "timeout", 504)
        self._check_cancelled()
        if process.returncode:
            raise GitFailure(stderr)
        return stdout

    def _inspect(self, repo, branch, *, fetch=False):
        """Keep all entries for collision checks, and index safe UI destinations once."""
        if fetch:
            self._git("fetch", "--no-tags", "origin", f"+{branch}:{branch}", repo=repo)
        head = self._git("rev-parse", "--verify", branch + "^{commit}", repo=repo).decode().strip()
        listing = self._git("ls-tree", "-r", "-t", "-l", "-z", head, repo=repo)
        entries = {}
        files = {}
        folders = []
        for record in listing.split(b"\0"):
            if not record:
                continue
            metadata, raw_path = record.split(b"\t", 1)
            mode, _, oid, size = metadata.decode("ascii").split()
            path = raw_path.decode("utf-8", "surrogateescape")
            entries[path] = {"mode": mode, "oid": oid}
            folder = mode == DIRECTORY_MODE
            if not folder and (mode not in FILE_MODES or not path.lower().endswith(".pdf")):
                continue
            try:
                self.validate_path(path + "/figure.pdf" if folder else path)
            except BridgeError:
                continue
            if folder:
                folders.append(path)
            else:
                files[path] = {"path": path, "oid": oid, "size": int(size)}
        return head, entries, dict(sorted(files.items())), sorted(folders)

    def _publish(self, repo, branch, url, inspected):
        with self._state_lock:
            self._repo, self._branch, self._url = repo, branch, url
            self._head, self._entries, self._files, self._folders = inspected

    def _reload(self, *, fetch=True):
        inspected = self._inspect(self._repo, self._branch, fetch=fetch)
        self._publish(self._repo, self._branch, self._url, inspected)

    def _cached_branch(self, repo, url):
        """Validate local metadata before contacting a cached repository's remote."""
        if not repo.exists() and not repo.is_symlink():
            return None
        info = repo.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise BridgeError("The cached Overleaf repository is not a directory owned by this user.", "cache_error", 500)
        try:
            if self._git("rev-parse", "--is-bare-repository", repo=repo).strip() != b"true":
                return None
            if self._git("config", "--local", "--get-all", "remote.origin.url", repo=repo).decode().strip() != url:
                return None
            branch = self._git("symbolic-ref", "HEAD", repo=repo).decode().strip()
            if not branch.startswith("refs/heads/"):
                return None
            self._inspect(repo, branch)
            return branch
        except (GitFailure, UnicodeError):
            return None

    def _clear_connection(self):
        with self._state_lock:
            self._repo = self._branch = self._url = self._head = None
            self._entries, self._files, self._folders = {}, {}, []

    def connect(self, url, operation=None, token=None):
        url = self.validate_url(url)
        if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token)):
            raise BridgeError("Enter a valid Overleaf Git authentication token.", "invalid_token")
        with self._operation(operation), self._lock_cache(url) as repo:
            try:
                if token is not None:
                    self._clear_token()
                    self._credentials = TokenCache()
                    self._credentials.store(token)
                self._connect_repository(repo, url)
            except Exception:
                if token is not None:
                    self._clear_token()
                raise
            return self.snapshot()

    def _connect_repository(self, repo, url):
        branch = self._cached_branch(repo, url)
        if branch:
            debug_log("cache: reusing " + str(repo))
            # Network failures leave a good cache intact, never trigger another clone.
            inspected = self._inspect(repo, branch, fetch=True)
        else:
            if repo.exists():
                debug_log("cache: rebuilding invalid repository " + str(repo))
                if self._repo == repo:
                    self._clear_connection()
                shutil.rmtree(repo)
            debug_log("cache: cloning into " + str(repo))
            # Publish only a complete clone. Failure/cancellation removes the staging directory.
            with tempfile.TemporaryDirectory(dir=repo.parent, prefix="clone-") as temporary:
                staged = Path(temporary) / "project.git"
                self._git("clone", "--bare", "--", url, str(staged), repo=temporary)
                branch = self._git("symbolic-ref", "HEAD", repo=staged).decode().strip()
                if not branch.startswith("refs/heads/"):
                    raise BridgeError("The project has no default Git branch.", "git_error", 502)
                inspected = self._inspect(staged, branch)
                self._check_cancelled()
                staged.rename(repo)
        self._check_cancelled()
        self._publish(repo, branch, url, inspected)

    def refresh(self, operation=None):
        with self._operation(operation, repository=True):
            self._reload()
            return self.snapshot()

    def disconnect(self, operation=None):
        with self._operation(operation):
            self._clear_connection()
            return self.snapshot()

    def read_pdf(self, path, oid, operation=None):
        self.validate_path(path)
        with self._operation(operation, repository=True):
            file = self._files.get(path)
            if not file or file["oid"] != oid:
                raise BridgeError("This PDF has changed. Refresh the project and select it again.", "conflict", 409)
            if file["size"] > MAX_PDF_BYTES:
                raise BridgeError("This PDF exceeds the 50 MiB limit.", "too_large", 413)
            data = self._git("cat-file", "blob", oid)
            if not data.startswith(b"%PDF-"):
                raise BridgeError("The selected file is not a PDF.", "invalid_pdf")
            return data

    def _target_oid(self, path):
        parts = path.split("/")
        for count in range(1, len(parts)):
            parent = self._entries.get("/".join(parts[:count]))
            if parent and parent["mode"] != DIRECTORY_MODE:
                raise BridgeError("A file or symbolic link occupies a parent folder of this path.", "conflict", 409)
        target = self._entries.get(path)
        if target and target["mode"] not in FILE_MODES:
            raise BridgeError("This path is a folder or symbolic link. Choose another PDF path.", "conflict", 409)
        return target["oid"] if target else ""

    def _author(self):
        identity = {}
        for key, fallback in (("name", "kuroko 2"), ("email", "kuroko2@localhost")):
            try:
                value = self._git("config", "--get", "user." + key).decode("utf-8").strip()
            except GitFailure:
                value = fallback
            identity["GIT_AUTHOR_" + key.upper()] = value or fallback
            identity["GIT_COMMITTER_" + key.upper()] = value or fallback
        return identity

    def _commit_pdf(self, path, oid, head):
        with tempfile.TemporaryDirectory(dir=self._repo.parent, prefix="index-") as directory:
            env = {"GIT_INDEX_FILE": str(Path(directory) / "index"), **self._author()}
            self._git("read-tree", head, env_extra=env)
            mode = self._entries.get(path, {}).get("mode", "100644")
            self._git("update-index", "--add", "--cacheinfo", mode, oid, path, env_extra=env)
            tree = self._git("write-tree", env_extra=env).decode().strip()
            return self._git(
                "-c", "commit.gpgSign=false", "commit-tree", tree, "-p", head,
                "-m", "Update " + path, env_extra=env,
            ).decode().strip()

    def upload(self, path, expected, data, operation=None, expected_project=None):
        self.validate_path(path)
        if not isinstance(expected, str) or (expected and not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected)):
            raise BridgeError("Invalid previous PDF identifier.")
        if len(data) > MAX_PDF_BYTES:
            raise BridgeError("This PDF exceeds the 50 MiB limit.", "too_large", 413)
        if not data.startswith(b"%PDF-"):
            raise BridgeError("Only PDF files can be uploaded.", "invalid_pdf")
        with self._operation(operation, repository=True):
            if expected_project is not None and expected_project != self._url:
                raise BridgeError(
                    "The connected project changed in another tab. Reconnect to the intended project before uploading.",
                    "project_changed", 409,
                )
            self._reload()
            oid = self._git("hash-object", "-w", "--stdin", data=data).decode().strip()
            current = self._target_oid(path)
            if current == oid:
                return self.snapshot(result="unchanged", path=path)
            if current != expected:
                raise BridgeError("This PDF changed on Overleaf. Refresh and confirm the replacement again.", "conflict", 409)
            self._push_pdf(path, oid, expected)
            return self.snapshot(result="uploaded", path=path)

    def _push_pdf(self, path, oid, expected):
        """Retry once on a newer commit, only if the destination itself is unchanged."""
        for attempt in range(2):
            head = self._head
            commit = self._commit_pdf(path, oid, head)
            try:
                self._git("push", "origin", f"{commit}:{self._branch}")
            except BridgeError as error:
                self._verify_push(error)
                current = self._target_oid(path)
                if current == oid:
                    return
                if self._head == head:
                    raise
                if current == expected and attempt == 0:
                    continue
                raise BridgeError("The project changed during upload. Refresh and try again.", "conflict", 409)
            self._git("update-ref", self._branch, commit)
            self._reload(fetch=False)
            return

    def _verify_push(self, error):
        # A lost response can follow a successful push. Read the remote before retrying.
        cancelled = BridgeError("Upload cancelled. Refresh the project to check whether the PDF reached Overleaf.",
                                "cancelled", 409)
        if error.code == "cancelled":
            raise cancelled from None
        if not isinstance(error, GitFailure) and error.code != "timeout":
            raise error
        try:
            self._reload()
        except BridgeError as failure:
            if failure.code == "cancelled":
                raise cancelled from None
            raise BridgeError("The upload could not be confirmed. Refresh the project before trying again.",
                              "git_error", 502) from None

    def close(self):
        with self._state_lock:
            if self._active:
                self._cancelled.set()
                self._stop_process(self._process)
        with self._operation_lock:
            self._clear_connection()
            self._clear_token()


class Handler(BaseHTTPRequestHandler):
    # Request logs can contain project paths; errors are returned to the app.
    def log_message(self, format, *args):
        pass

    def _send(self, status, data, content_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, value, status=200):
        self._send(status, json.dumps(value).encode("utf-8"))

    def _validate_request(self, public=False):
        host = self.headers.get("Host", "")
        if host not in self.server.hosts:
            raise BridgeError("Invalid local server host.", "forbidden", 403)
        origin = self.headers.get("Origin")
        # Same-origin GET requests often omit Origin. POST must always match.
        if (self.command == "POST" or origin is not None) and origin != "http://" + host:
            raise BridgeError("Only this local app can access the Git bridge.", "forbidden", 403)
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise BridgeError("Cross-site requests are not allowed.", "forbidden", 403)
        if not public and not hmac.compare_digest(
            self.headers.get("X-Kuroko-Session", "").encode("utf-8"), self.server.bridge.session.encode("ascii")
        ):
            raise BridgeError("Open the full URL printed by the running kuroko2.sh.", "session", 403)

    def _body(self, content_type, limit):
        if self.headers.get("Transfer-Encoding"):
            raise BridgeError("Transfer encoding is not supported.")
        if self.headers.get_content_type() != content_type:
            raise BridgeError("Unexpected request content type.", "content_type", 415)
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,20}", length):
            raise BridgeError("A request content length is required.")
        length = int(length)
        if length > limit:
            raise BridgeError("The request exceeds the size limit.", "too_large", 413)
        data = self.rfile.read(length)
        if len(data) != length:
            raise BridgeError("The request body was incomplete.")
        return data

    def _json_body(self):
        try:
            data = json.loads(self._body("application/json", MAX_JSON_BYTES))
        except ValueError:
            raise BridgeError("Invalid JSON request.") from None
        if not isinstance(data, dict):
            raise BridgeError("Expected a JSON object.")
        return data

    def _dispatch(self):
        bridge = self.server.bridge
        url = urlsplit(self.path)
        path = url.path
        public = self.command in ("GET", "HEAD") and path in ("/", "/index.html")
        self._validate_request(public)
        if public:
            return self._send(200, self.server.index_file.read_bytes(), "text/html; charset=utf-8")
        if self.command == "GET" and path == "/api/overleaf":
            return self._json(bridge.snapshot())

        operation = self.headers.get("X-Kuroko-Operation")
        query = parse_qs(url.query, keep_blank_values=True)

        def parameter(name):
            values = query.get(name, [])
            if len(values) != 1:
                raise BridgeError("Missing or repeated query parameter: " + name)
            return values[0]

        if self.command == "GET" and path == "/api/overleaf/pdf":
            data = bridge.read_pdf(parameter("path"), parameter("oid"), operation)
            return self._send(200, data, "application/pdf")
        if self.command == "POST" and path == "/api/overleaf/upload":
            data = self._body("application/pdf", MAX_PDF_BYTES)
            result = bridge.upload(parameter("path"), parameter("expected"), data, operation,
                                   expected_project=parameter("project"))
            return self._json(result)
        actions = {
            "/api/overleaf/connect": lambda body: bridge.connect(body.get("url"), operation, token=body.get("token")),
            "/api/overleaf/refresh": lambda _: bridge.refresh(operation),
            "/api/overleaf/disconnect": lambda _: bridge.disconnect(operation),
            "/api/overleaf/cancel": lambda body: bridge.cancel(body.get("operation")),
        }
        if self.command == "POST" and path in actions:
            return self._json(actions[path](self._json_body()))
        raise BridgeError("Not found.", "not_found", 404)

    def _handle(self):
        self.connection.settimeout(30)
        try:
            self._dispatch()
        except BridgeError as error:
            self._json({"error": str(error), "code": error.code}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            self._json({"error": "The local server could not complete the request.", "code": "server_error"}, 500)

    do_GET = do_POST = do_HEAD = _handle

    def do_OPTIONS(self):
        self._json({"error": "Cross-origin access is not supported.", "code": "forbidden"}, 403)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, port, index_file, bridge):
        self.index_file = index_file
        self.bridge = bridge
        super().__init__(("127.0.0.1", port), Handler)
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        if self.server_port == 80:
            self.hosts.update(("127.0.0.1", "localhost"))
        self.launch_url = f"http://127.0.0.1:{self.server_port}/#kuroko={bridge.session}"

    def server_close(self):
        super().server_close()
        self.bridge.close()


def make_server(index_file, port=0, bridge=None):
    return LocalServer(port, Path(index_file), bridge or OverleafBridge())


def make_available_server(index_file, port):
    for candidate in range(port, 65536):
        try:
            return make_server(index_file, candidate)
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
    raise OSError(errno.EADDRINUSE, f"No available port between {port} and 65535.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--port", type=int, default=30080)
    args = parser.parse_args()
    if not args.index.is_file():
        parser.error("the HTML file does not exist")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        server = make_available_server(args.index, args.port)
    except OSError as error:
        parser.exit(1, f"Could not start the local server: {error}\n")
    with server:
        if server.server_port != args.port:
            print(f"Port {args.port} is in use; using port {server.server_port}.", flush=True)
        print(f"kuroko 2 URL: {server.launch_url}", flush=True)
        print("Keep this URL private. It grants access to this launcher's Git connection.", flush=True)
        print("Press Ctrl+C to stop the server.", flush=True)
        if os.environ.get("KUROKO_DEBUG") == "1":
            print("Git debugging is enabled. Commands and results appear in this terminal.", flush=True)
        with suppress(KeyboardInterrupt):
            server.serve_forever()


if __name__ == "__main__":
    main()
