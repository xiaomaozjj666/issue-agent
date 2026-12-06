"""GitHub REST API client with retry, connection pooling, and tree analysis.

Design decisions:
- Transient failures (5xx, network errors) are retried with exponential
  back-off; rate-limit responses (403/429) are surfaced immediately so
  callers can react.
- Connection pool limits prevent file-descriptor exhaustion under load.
- All file content is validated (base64, binary sniff) before returning.
"""

import asyncio
import base64
import binascii
import logging
import re
from collections import OrderedDict
from time import monotonic
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from app.models import AnalysisReport, IssueData, SourceFile

logger = logging.getLogger(__name__)

ISSUE_PATH = re.compile(r"^/([^/]+)/([^/]+)/issues/(\d+)/?$")
SOURCE_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".css",
    ".go",
    ".h",
    ".hpp",
    ".html",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".scss",
    ".sh",
    ".sql",
    ".svelte",
    ".swift",
    ".ts",
    ".tsx",
    ".vue",
}
SKIP_PARTS = {
    ".git",
    ".github",
    ".idea",
    ".next",
    ".venv",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "target",
    "vendor",
}
STOP_WORDS = {
    "the",
    "and",
    "that",
    "this",
    "with",
    "from",
    "when",
    "issue",
    "for",
    "are",
    "was",
    "were",
    "but",
    "not",
    "you",
    "your",
    "have",
    "has",
    "had",
    "all",
    "any",
    "can",
    "will",
    "would",
    "could",
    "should",
    "does",
    "did",
    "done",
    "into",
    "our",
    "their",
    "them",
    "they",
    "its",
    "about",
    "than",
    "then",
    "what",
    "which",
    "where",
    "while",
    "there",
    "here",
    "just",
    "like",
    "also",
    "very",
    "some",
    "such",
    "more",
    "most",
    "make",
    "makes",
    "made",
    "use",
    "using",
    "used",
    "get",
    "getting",
    "got",
    "via",
    "per",
    "out",
    "now",
    "still",
    "even",
    "bug",
    "feature",
    "request",
    "please",
    "help",
    "thanks",
    "thank",
}
RATE_LIMIT_STATUSES = {403, 429}


def _cache_value_size(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (list, tuple)):
        return sum(_cache_value_size(item) for item in value)
    return len(repr(value).encode("utf-8"))


class GitHubError(RuntimeError):
    pass


class GitHubResourceError(GitHubError):
    """Raised when the target resource is unavailable (404/410/451).

    This indicates a client-side issue (bad URL, disabled feature, etc.)
    rather than a server or network failure.
    """

    pass


class GitHubRateLimitError(GitHubError):
    pass


class GitHubFileSkipped(GitHubError):
    pass


class GitHubPRCreatedError(GitHubError):
    """The PR was created on GitHub, but the response could not be validated.

    Callers must NOT roll back the branch in this case: deleting the branch would
    close the PR that was just created.
    """


def parse_issue_url(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        raise ValueError("issue_url must be an https://github.com URL")
    match = ISSUE_PATH.fullmatch(parsed.path)
    if not match:
        raise ValueError("issue_url must match https://github.com/owner/repo/issues/123")
    return match.group(1), match.group(2), int(match.group(3))


class GitHubClient:
    """Async GitHub REST API client with retry and connection pooling.

    Usage::

        async with GitHubClient(token, timeout=30) as gh:
            issue = await gh.get_issue(owner, repo, number)
    """

    def __init__(
        self,
        token: str | None = None,
        max_file_bytes: int = 512_000,
        *,
        timeout: float = 30.0,
        max_retries: int = 3,
        write_enabled: bool = False,
        cache_ttl: float = 300.0,
        cache_max_entries: int = 512,
        cache_max_bytes: int = 67_108_864,
        max_tree_entries: int = 200_000,
        close_on_exit: bool = True,
    ) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-issue-agent",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.AsyncClient(
            base_url="https://api.github.com",
            headers=headers,
            timeout=timeout,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            # GitHub API returns 301 for case-mismatched owner/repo (e.g.
            # httpie/httpie -> HTTPie/httpie). Follow redirects so callers
            # always see the real 200 response, not a 3xx body that
            # would break .json() parsing.
            follow_redirects=True,
        )
        self._max_file_bytes = max_file_bytes
        self._max_retries = max_retries
        self._write_enabled = write_enabled
        self._cache_ttl = cache_ttl
        self._cache_max_entries = cache_max_entries
        self._cache_max_bytes = cache_max_bytes
        self._max_tree_entries = max_tree_entries
        self._close_on_exit = close_on_exit
        self._cache: OrderedDict[str, tuple[float, Any, int]] = OrderedDict()
        self._cache_state = {"bytes": 0}
        self._cache_lock = asyncio.Lock()
        self.cache_hits = 0
        self.cache_misses = 0

    async def __aenter__(self) -> "GitHubClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._close_on_exit:
            await self._client.aclose()

    async def aclose(self) -> None:
        # fork 共享父客户端的 httpx 连接池，不能关闭它
        if self._close_on_exit:
            await self._client.aclose()

    def fork(self) -> "GitHubClient":
        """Return a lightweight request view sharing transport and cache state.

        Cache counters remain local to the fork, so concurrent investigations
        can report accurate per-session hit/miss metrics.
        """
        forked = object.__new__(GitHubClient)
        forked._client = self._client
        forked._max_file_bytes = self._max_file_bytes
        forked._max_retries = self._max_retries
        forked._write_enabled = self._write_enabled
        forked._cache_ttl = self._cache_ttl
        forked._cache_max_entries = self._cache_max_entries
        forked._cache_max_bytes = self._cache_max_bytes
        forked._max_tree_entries = self._max_tree_entries
        forked._close_on_exit = False
        forked._cache = self._cache
        forked._cache_state = self._cache_state
        forked._cache_lock = self._cache_lock
        forked.cache_hits = 0
        forked.cache_misses = 0
        return forked

    async def _cache_get(self, key: str) -> Any | None:
        if self._cache_ttl <= 0:
            self.cache_misses += 1
            return None
        now = monotonic()
        async with self._cache_lock:
            cached = self._cache.get(key)
            if cached is None or cached[0] <= now:
                if cached is not None:
                    self._cache.pop(key, None)
                    self._cache_state["bytes"] -= cached[2]
                self.cache_misses += 1
                return None
            self._cache.move_to_end(key)
            self.cache_hits += 1
            return cached[1]

    async def _cache_set(self, key: str, value: Any) -> None:
        if self._cache_ttl <= 0:
            return
        size = _cache_value_size(value)
        if size > self._cache_max_bytes:
            return
        async with self._cache_lock:
            previous = self._cache.pop(key, None)
            if previous is not None:
                self._cache_state["bytes"] -= previous[2]
            self._cache[key] = (monotonic() + self._cache_ttl, value, size)
            self._cache_state["bytes"] += size
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max_entries or self._cache_state["bytes"] > self._cache_max_bytes:
                _old_key, (_expires, _value, old_size) = self._cache.popitem(last=False)
                self._cache_state["bytes"] -= old_size

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Perform an HTTP request, wrapping transport errors as GitHubError.

        Unlike ``_get``, this does NOT retry — write operations must be
        idempotent-safe and we don't want to duplicate branch/file creation.
        Transport-level failures (timeout, network, protocol) are converted to
        ``GitHubError`` so callers' ``except GitHubError`` blocks (rollback,
        502 mapping) fire correctly instead of leaking as 500.
        """
        try:
            return await self._client.request(method, path, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            raise GitHubError(f"GitHub {method} request failed: {exc}") from exc

    async def _get(self, path: str, **kwargs: Any) -> httpx.Response:
        """Perform a GET request with exponential back-off for transient errors.

        Rate-limit responses (403/429) raise immediately without retry.
        Server errors (5xx) and transport failures (timeouts, network errors,
        remote protocol errors) are retried up to ``self._max_retries`` times
        with exponential delay.
        """
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.get(path, **kwargs)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    delay = 0.5 * (2**attempt)
                    logger.warning(
                        "GitHub request %s failed (attempt %d): %s: %s; retrying in %.1fs",
                        path,
                        attempt + 1,
                        type(exc).__name__,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise GitHubError(f"GitHub request failed after {self._max_retries + 1} attempts: {exc}") from exc

            if response.status_code in RATE_LIMIT_STATUSES:
                # GitHub 的 429 一定是限流；403 则可能是限流，也可能是权限不足
                # （token 无访问权、私有仓库等）。只有带限流头时才按限流处理，
                # 否则让权限错误落到下方通用的 4xx 分支，避免误导性报错。
                retry_after = response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Reset")
                rate_limited = (
                    response.status_code == 429
                    or response.headers.get("X-RateLimit-Remaining") == "0"
                    or retry_after is not None
                )
                if rate_limited:
                    detail = f"GitHub API rate limit hit (status {response.status_code})"
                    if retry_after:
                        detail += f"; retry hint: {retry_after}"
                    raise GitHubRateLimitError(detail)

            if response.status_code >= 500 and attempt < self._max_retries:
                delay = 0.5 * (2**attempt)
                logger.warning(
                    "GitHub %s returned %d (attempt %d); retrying in %.1fs",
                    path,
                    response.status_code,
                    attempt + 1,
                    delay,
                )
                await asyncio.sleep(delay)
                continue

            if response.status_code >= 400:
                try:
                    payload = response.json()
                    message = payload.get("message", response.text) if isinstance(payload, dict) else response.text
                except ValueError:
                    message = response.text
                # 4xx 客户端错误中，404/410/451 属于"资源不可用"——用户输入问题而非网关故障
                if response.status_code in (404, 410, 451):
                    raise GitHubResourceError(f"GitHub API returned {response.status_code}: {message}")
                raise GitHubError(f"GitHub API returned {response.status_code}: {message}")
            return response

        # Should not reach here, but satisfy type checker
        raise GitHubError(f"GitHub request failed: {last_exc}")  # pragma: no cover

    @staticmethod
    def _repo_segment(owner: str, repo: str) -> str:
        return f"{quote(owner, safe='')}/{quote(repo, safe='')}"

    async def get_issue(self, owner: str, repo: str, number: int) -> IssueData:
        repo_segment = self._repo_segment(owner, repo)
        try:
            issue = (await self._get(f"/repos/{repo_segment}/issues/{number}")).json()
        except GitHubResourceError as exc:
            # 410 = Issues disabled; 404 = repo/issue not found
            msg = str(exc)
            if "410" in msg:
                raise GitHubResourceError(
                    f"Issues are disabled for {owner}/{repo}. "
                    f"The repository owner needs to enable Issues in Settings → General → Features."
                ) from exc
            raise GitHubResourceError(
                f"Issue #{number} not found in {owner}/{repo}. "
                f"Please verify the URL is correct and the repository is accessible."
            ) from exc
        if "pull_request" in issue:
            raise GitHubResourceError(
                f"The supplied URL (https://github.com/{owner}/{repo}/issues/{number}) "
                f"points to a pull request, not an issue. "
                f"Use https://github.com/{owner}/{repo}/pull/{number} to view the PR, "
                f"or pick an issue from https://github.com/{owner}/{repo}/issues."
            )

        async def fetch_comments() -> list[str]:
            # 分页拉取全部评论：热门 issue 常有上百条评论，首屏 30 条会丢失关键上下文。
            # per_page=100（GitHub API 最大值）减少请求次数，上限 200 条避免极端仓库拖垮分析。
            comments: list[str] = []
            page = 1
            max_comment_pages = 2
            while page <= max_comment_pages:
                response = await self._get(
                    f"/repos/{repo_segment}/issues/{number}/comments",
                    params={"per_page": 100, "page": page},
                )
                payload = response.json()
                if not isinstance(payload, list):
                    raise GitHubError(
                        f"Unexpected comments payload type {type(payload).__name__} for "
                        f"{owner}/{repo}#{number}; expected list"
                    )
                if not payload:
                    break
                comments.extend(item.get("body") or "" for item in payload if isinstance(item, dict))
                if 'rel="next"' not in response.headers.get("Link", ""):
                    break
                page += 1
            return comments

        # 仓库元数据与评论互不依赖，并发请求可省去至少一个网络往返。
        repository_response, comments = await asyncio.gather(
            self._get(f"/repos/{repo_segment}"),
            fetch_comments(),
        )
        repository = repository_response.json()
        # 获取默认分支 HEAD commit SHA，用于生成稳定的 GitHub blob 链接
        # （避免仓库后续提交导致 blob/HEAD/ 链接指向已变化的代码）
        head_sha = ""
        try:
            default_branch = quote(str(repository.get("default_branch", "main")), safe="")
            branch_resp = await self._get(f"/repos/{repo_segment}/branches/{default_branch}")
            branch_data = branch_resp.json()
            head_sha = branch_data.get("commit", {}).get("sha", "") if isinstance(branch_data, dict) else ""
        except GitHubError:
            # 获取 SHA 失败不阻断分析，降级为 HEAD
            pass
        if len(comments) > 200:
            logger.info("Issue %s/%s#%d has %d comments; truncated to first 200", owner, repo, number, len(comments))
        return IssueData(
            owner=owner,
            repo=repo,
            number=number,
            title=issue["title"],
            body=issue.get("body") or "",
            labels=[label["name"] for label in issue.get("labels", [])],
            comments=comments,
            default_branch=repository["default_branch"],
            head_sha=head_sha,
        )

    async def get_tree(self, issue: IssueData) -> list[str]:
        branch = quote(issue.default_branch, safe="")
        repo_segment = self._repo_segment(issue.owner, issue.repo)
        cache_key = f"tree:{repo_segment}:{issue.head_sha or issue.default_branch}"
        cached = await self._cache_get(cache_key)
        if cached is not None:
            return list(cached)
        try:
            response = await self._get(
                f"/repos/{repo_segment}/git/trees/{branch}",
                params={"recursive": "1"},
            )
        except GitHubError as error:
            if "409" in str(error):
                raise GitHubError("Repository is empty, no tree available for analysis") from error
            raise
        tree = response.json()
        if tree.get("truncated"):
            logger.info("Recursive GitHub tree was truncated; falling back to hierarchical traversal")
            paths = await self._get_large_tree(repo_segment, issue.default_branch)
        else:
            paths = [item["path"] for item in tree.get("tree", []) if item.get("type") == "blob"]
        if len(paths) > self._max_tree_entries:
            raise GitHubError(
                f"Repository contains more than {self._max_tree_entries} files; "
                "narrow the repository or raise the limit"
            )
        await self._cache_set(cache_key, tuple(paths))
        return paths

    async def _get_large_tree(self, repo_segment: str, root_ref: str) -> list[str]:
        """Recover a truncated recursive tree by walking only truncated subtrees."""

        async def collect(ref: str, prefix: str, depth: int = 0) -> list[str]:
            if depth > 50:
                raise GitHubError("Repository tree nesting exceeds the safe traversal depth")
            recursive = (
                await self._get(
                    f"/repos/{repo_segment}/git/trees/{quote(ref, safe='')}",
                    params={"recursive": "1"},
                )
            ).json()
            entries = recursive.get("tree", []) if isinstance(recursive, dict) else []
            if not recursive.get("truncated"):
                return [
                    f"{prefix}{item['path']}"
                    for item in entries
                    if isinstance(item, dict) and item.get("type") == "blob" and isinstance(item.get("path"), str)
                ]

            shallow = (await self._get(f"/repos/{repo_segment}/git/trees/{quote(ref, safe='')}")).json()
            shallow_entries = shallow.get("tree", []) if isinstance(shallow, dict) else []
            files = [
                f"{prefix}{item['path']}"
                for item in shallow_entries
                if isinstance(item, dict) and item.get("type") == "blob" and isinstance(item.get("path"), str)
            ]
            subtrees = [
                (str(item["sha"]), f"{prefix}{item['path']}/")
                for item in shallow_entries
                if isinstance(item, dict)
                and item.get("type") == "tree"
                and isinstance(item.get("path"), str)
                and item.get("sha")
            ]
            for start in range(0, len(subtrees), 6):
                chunk = subtrees[start : start + 6]
                nested = await asyncio.gather(*(collect(sha, path, depth + 1) for sha, path in chunk))
                for child_files in nested:
                    files.extend(child_files)
                    if len(files) > self._max_tree_entries:
                        raise GitHubError(
                            f"Repository contains more than {self._max_tree_entries} files; traversal stopped"
                        )
            return files

        return await collect(root_ref, "")

    async def get_file(self, issue: IssueData, path: str) -> SourceFile:
        encoded_path = quote(path, safe="/")
        repo_segment = self._repo_segment(issue.owner, issue.repo)
        cache_key = f"file:{repo_segment}:{issue.head_sha or issue.default_branch}:{path}"
        cached = await self._cache_get(cache_key)
        if cached is not None:
            return SourceFile(path=path, content=str(cached))
        response = await self._get(
            f"/repos/{repo_segment}/contents/{encoded_path}",
            params={"ref": issue.default_branch},
        )
        data = response.json()
        size = data.get("size")
        if isinstance(size, int) and size > self._max_file_bytes:
            raise GitHubFileSkipped(f"File {path} is {size} bytes, exceeds limit {self._max_file_bytes}")
        if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
            raise GitHubFileSkipped(f"Unsupported file response for {path}")
        try:
            raw = base64.b64decode("".join(data["content"].split()), validate=True)
        except (ValueError, binascii.Error) as error:
            raise GitHubFileSkipped(f"Invalid file content for {path}") from error
        if b"\x00" in raw:
            raise GitHubFileSkipped(f"Binary file skipped: {path}")
        content = raw.decode("utf-8", errors="replace")
        await self._cache_set(cache_key, content)
        return SourceFile(path=path, content=content)

    # ── v0.3.0 extended API ─────────────────────────────────────────

    async def get_file_history(self, issue: IssueData, path: str, max_commits: int = 10) -> list[dict]:
        repo_segment = self._repo_segment(issue.owner, issue.repo)
        response = await self._get(
            f"/repos/{repo_segment}/commits",
            params={"path": path, "per_page": min(max_commits, 30), "sha": issue.default_branch},
        )
        commits = response.json()
        if not isinstance(commits, list):
            return []
        return [
            {
                "sha": c.get("sha", "")[:7],
                "author": (c.get("commit", {}).get("author", {}).get("name", "unknown")),
                "date": (c.get("commit", {}).get("author", {}).get("date", "")[:10]),
                "message": (c.get("commit", {}).get("message", "").split("\n")[0][:120]),
            }
            for c in commits
        ]

    async def search_code(self, issue: IssueData, query: str, limit: int = 20) -> list[dict]:
        """Search repository-wide code without requiring the agent to read every candidate file."""
        normalized = " ".join(query.split()).strip()
        if not normalized or len(normalized) > 120:
            raise ValueError("Code search query must contain between 1 and 120 characters")
        if re.search(r"\b(?:repo|org|user|fork):", normalized, re.IGNORECASE):
            raise ValueError("Code search query cannot override repository scope")
        repo_filter = f"repo:{issue.owner}/{issue.repo}"
        response = await self._get(
            "/search/code",
            params={"q": f"{normalized} {repo_filter}", "per_page": max(1, min(limit, 30))},
            headers={"Accept": "application/vnd.github.text-match+json"},
        )
        payload = response.json()
        items = payload.get("items", []) if isinstance(payload, dict) else []
        results: list[dict] = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            fragments = [
                match.get("fragment", "")[:500]
                for match in item.get("text_matches", [])
                if isinstance(match, dict) and match.get("fragment")
            ]
            results.append({"path": item["path"], "fragments": fragments[:3]})
        return results

    async def list_branches(self, owner: str, repo: str) -> list[dict]:
        repo_segment = self._repo_segment(owner, repo)
        response = await self._get(f"/repos/{repo_segment}/branches", params={"per_page": 30})
        branches = response.json()
        if not isinstance(branches, list):
            return []
        return [
            {
                "name": b.get("name", ""),
                "sha": (b.get("commit", {}).get("sha", "")[:7]),
                "protected": b.get("protected", False),
            }
            for b in branches
        ]

    async def list_open_issues(self, owner: str, repo: str, limit: int = 10) -> list[int]:
        """List numbers of recently created open issues (pull requests excluded).

        Used by batch analysis to expand a repository URL into concrete issues.
        """
        repo_segment = self._repo_segment(owner, repo)
        response = await self._get(
            f"/repos/{repo_segment}/issues",
            params={
                "state": "open",
                "sort": "created",
                "direction": "desc",
                "per_page": max(1, min(limit, 100)),
            },
        )
        payload = response.json()
        if not isinstance(payload, list):
            raise GitHubError("Unexpected GitHub issues payload")
        numbers = [
            item["number"]
            for item in payload
            if isinstance(item, dict) and isinstance(item.get("number"), int) and "pull_request" not in item
        ]
        return numbers[:limit]

    async def get_file_at_commit(self, issue: IssueData, path: str, sha: str) -> SourceFile:
        encoded_path = quote(path, safe="/")
        repo_segment = self._repo_segment(issue.owner, issue.repo)
        # 缓存 (path, sha) 组合：同一调查中可能多次对比同一文件历史版本
        cache_key = f"commit:{repo_segment}:{sha}:{encoded_path}"
        cached = await self._cache_get(cache_key)
        if cached is not None:
            return cached
        response = await self._get(
            f"/repos/{repo_segment}/contents/{encoded_path}",
            params={"ref": sha},
        )
        data = response.json()
        if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
            raise GitHubFileSkipped(f"Unsupported file response for {path} at {sha}")
        try:
            raw = base64.b64decode("".join(data["content"].split()), validate=True)
        except (ValueError, binascii.Error) as error:
            raise GitHubFileSkipped(f"Invalid file content for {path}") from error
        if b"\x00" in raw:
            raise GitHubFileSkipped(f"Binary file skipped: {path}")
        source = SourceFile(path=path, content=raw.decode("utf-8", errors="replace"))
        await self._cache_set(cache_key, source)
        return source

    def _check_write_mode(self) -> None:
        if not self._write_enabled:
            raise GitHubError("Write mode is disabled. Set WRITE_MODE=true to enable.")

    async def get_branch_sha(self, owner: str, repo: str, branch: str) -> str:
        repo_segment = self._repo_segment(owner, repo)
        encoded_branch = quote(branch, safe="")
        data = (await self._get(f"/repos/{repo_segment}/branches/{encoded_branch}")).json()
        sha = data.get("commit", {}).get("sha", "")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise GitHubError(f"GitHub returned an invalid SHA for branch {branch}")
        return sha

    async def get_file_sha(self, owner: str, repo: str, path: str, ref: str) -> str | None:
        repo_segment = self._repo_segment(owner, repo)
        encoded_path = quote(path, safe="/")
        # 复用 _get 获得 5xx 重试 + 限流处理，与其他 GET 方法保持一致。
        # _get 对 404 抛 GitHubError("GitHub API returned 404: ...")，这里捕获并转为 None。
        try:
            response = await self._get(
                f"/repos/{repo_segment}/contents/{encoded_path}",
                params={"ref": ref},
            )
        except GitHubError as exc:
            # 严格匹配 "returned 404" 前缀，避免误捕获含 404 的其他错误消息
            if "GitHub API returned 404:" in str(exc):
                return None
            raise
        sha = response.json().get("sha")
        return sha if isinstance(sha, str) and sha else None

    async def create_branch(self, owner: str, repo: str, branch: str, base_sha: str) -> dict:
        self._check_write_mode()
        repo_segment = self._repo_segment(owner, repo)
        response = await self._request(
            "POST",
            f"/repos/{repo_segment}/git/refs",
            json={"ref": f"refs/heads/{branch}", "sha": base_sha},
        )
        if response.status_code >= 400:
            raise GitHubError(f"Failed to create branch: {response.text}")
        return response.json()

    async def delete_branch(self, owner: str, repo: str, branch: str) -> None:
        """Best-effort rollback for a branch created by an incomplete PR workflow."""
        self._check_write_mode()
        repo_segment = self._repo_segment(owner, repo)
        encoded_branch = quote(branch, safe="")
        response = await self._request("DELETE", f"/repos/{repo_segment}/git/refs/heads/{encoded_branch}")
        if response.status_code not in {204, 404}:
            raise GitHubError(f"Failed to roll back branch: {response.text}")

    async def create_or_update_file(
        self,
        owner: str,
        repo: str,
        path: str,
        content: str,
        branch: str,
        message: str,
    ) -> dict:
        self._check_write_mode()
        repo_segment = self._repo_segment(owner, repo)
        payload = {
            "message": message,
            "content": base64.b64encode(content.encode()).decode(),
            "branch": branch,
        }
        current_sha = await self.get_file_sha(owner, repo, path, branch)
        if current_sha is not None:
            payload["sha"] = current_sha
        response = await self._request(
            "PUT",
            f"/repos/{repo_segment}/contents/{quote(path, safe='/')}",
            json=payload,
        )
        if response.status_code >= 400:
            raise GitHubError(f"Failed to write file: {response.text}")
        return response.json()

    async def create_pull_request(
        self,
        owner: str,
        repo: str,
        head: str,
        base: str,
        title: str,
        body: str,
        *,
        verification_proof: str | None = None,
    ) -> dict:
        self._check_write_mode()
        repo_segment = self._repo_segment(owner, repo)
        final_body = body
        if verification_proof and verification_proof.strip():
            proof = verification_proof.strip()
            if proof not in final_body:
                final_body = f"{final_body.rstrip()}\n\n---\n\n{proof}" if final_body.strip() else proof
        response = await self._request(
            "POST",
            f"/repos/{repo_segment}/pulls",
            json={"title": title, "body": final_body, "head": head, "base": base},
        )
        if response.status_code >= 400:
            raise GitHubError(f"Failed to create PR: {response.text}")
        data = response.json()
        pr_url = data.get("html_url", "")
        if not isinstance(pr_url, str) or not pr_url.startswith("https://github.com/"):
            # PR 已创建成功，但响应无法校验——抛专用异常，让调用方知道
            # 分支不能被回滚（删除分支会关闭刚创建的 PR）。
            raise GitHubPRCreatedError("GitHub created the pull request but returned an invalid URL")
        return {"pr_url": pr_url, "number": data.get("number", 0)}


def select_candidate_paths(paths: list[str], issue: IssueData, limit: int) -> list[str]:
    text = " ".join([issue.title, issue.body, *issue.labels, *issue.comments]).lower()
    tokens = {token for token in re.findall(r"[a-zA-Z_][a-zA-Z0-9_.-]{2,}", text) if token not in STOP_WORDS}
    scored: list[tuple[int, str]] = []
    for path in paths:
        lowered = path.lower()
        parts = set(lowered.split("/"))
        suffix = "." + lowered.rsplit(".", 1)[-1] if "." in lowered else ""
        if suffix not in SOURCE_EXTENSIONS or parts & SKIP_PARTS:
            continue
        path_tokens = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", lowered))
        score = sum(6 for token in tokens if token in path_tokens)
        score += sum(3 for token in tokens if token not in path_tokens and token in lowered)
        if any(name in lowered for name in ("test", "spec")):
            score += 1
        if lowered.startswith(("src/", "app/", "lib/", "packages/")):
            score += 2
        scored.append((score, path))
    scored.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    return [path for _, path in scored[:limit]]


# 匹配 issue 文本中显式提到的文件路径，如 src/requests/models.py、requests/models.py、models.py。
# 必须包含扩展名，避免误匹配普通单词。前导边界用 [^\w/.-] 排除 URL 片段或变量名。
_FILE_REF_PATTERN = re.compile(
    r"(?:^|[^\w/.-])"
    r"((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_-]+\.[A-Za-z]\w{1,10}"
    r"|[A-Za-z0-9_-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|c|cc|cpp|h|hpp|cs|rb|php|kt|swift|sql|sh|css|scss|html|svelte|vue))"
)


def extract_referenced_paths(text: str, tree: list[str]) -> list[str]:
    """Extract file paths mentioned in `text` that actually exist in `tree`.

    Returns paths in first-mention order, deduplicated. Used to force-read
    source files the issue text explicitly cites (e.g. `src/requests/models.py`
    in a bug report) so the agent never produces a speculative root cause.
    """
    if not text or not tree:
        return []
    tree_set = set(tree)
    seen: set[str] = set()
    result: list[str] = []
    for match in _FILE_REF_PATTERN.finditer(text):
        candidate = match.group(1).strip(".")
        if candidate in tree_set and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def build_proof_carrying_pr_body(
    base_body: str,
    report: AnalysisReport | None,
    *,
    issue: IssueData | None = None,
    max_test_excerpt_chars: int = 600,
) -> str:
    """Attach a compact Verification Proof block to a PR body (re-exported for GitHub PR callers)."""
    from app.report_generator import build_proof_carrying_pr_body as _build

    return _build(base_body, report, issue=issue, max_test_excerpt_chars=max_test_excerpt_chars)
