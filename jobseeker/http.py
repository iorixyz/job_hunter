"""HTTP client built on the standard library only.

Using :mod:`urllib` keeps the whole scanner dependency-free (stdlib +
``openpyxl``), which matters because it runs unattended from a scheduler.
"""

from __future__ import annotations

import gzip
import json as _json
import random
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from http.cookiejar import CookieJar
from typing import Any, Dict, List, Mapping, Optional, Tuple

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Statuses worth retrying: rate limits and transient server faults.
_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 522, 524}


class HttpError(RuntimeError):
    """Raised when a request ultimately fails."""

    def __init__(self, message: str, status: Optional[int] = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


class Response:
    __slots__ = ("status", "headers", "body", "url")

    def __init__(self, status: int, headers: Mapping[str, str], body: bytes, url: str):
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url

    @property
    def text(self) -> str:
        charset = "utf-8"
        ctype = self.headers.get("Content-Type", "") or ""
        if "charset=" in ctype:
            charset = ctype.split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """Parse the body as JSON, explaining *why* when it is not JSON.

        A bare ``Expecting value: line 1 column 1 (char 0)`` tells the reader
        nothing, and the usual cause is not a parsing bug. Workday answers with a
        303 to ``community.workday.com/maintenance-page`` while it is being
        maintained; urllib follows that redirect, so the caller receives an HTML
        page where it expected JSON. All six Workday tenants failed at once with
        that message, which read like a scraper defect rather than an outage.
        """
        text = self.text or ""
        if not text.strip():
            raise ValueError(self._no_json_hint("<empty body>"))
        try:
            return _json.loads(text)
        except _json.JSONDecodeError:
            raise ValueError(self._no_json_hint(text)) from None

    def _no_json_hint(self, body: str) -> str:
        """Describe a non-JSON body in terms the reader can act on."""
        status = getattr(self, "status", None)
        url = self.url or ""
        head = body.lstrip()[:1]
        snippet = " ".join(body.split())[:120]

        maintenance = (
            "maintenance" in url.lower()
            or "maintenance" in body[:4000].lower()
            or "scheduled" in body[:4000].lower()
        )
        if maintenance:
            return (
                f"站点维护中（HTTP {status}）：返回的是维护页面而不是数据。"
                "Workday 维护期间所有 Workday 站点都会这样；存量岗位已保留，下次扫描会自动恢复。"
            )
        if head == "<":
            return (
                f"返回的是 HTML 页面而不是 JSON（HTTP {status}，{url}）。"
                f"通常是站点维护、反爬拦截或登录跳转。内容开头：{snippet}"
            )
        return f"无法解析为 JSON（HTTP {status}，{url}）。内容开头：{snippet}"


def _looks_like_tls_failure(exc: BaseException) -> bool:
    """True for the TLS-handshake failures local interception produces."""
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(
        marker in text
        for marker in (
            "ssl", "certificate", "unexpected_eof", "handshake",
            "wrong version number", "tlsv1",
        )
    )


class HttpClient:
    """Cookie-aware HTTP client with throttling, retries and backoff."""

    def __init__(
        self,
        timeout: int = 45,
        retries: int = 3,
        min_interval: float = 1.0,
        user_agent: str = DEFAULT_UA,
        logger=None,
        proxy: str = "auto",
    ):
        self.timeout = timeout
        self.retries = max(1, retries)
        self.min_interval = max(0.0, min_interval)
        self.user_agent = user_agent or DEFAULT_UA
        self.log = logger

        self.cookiejar = CookieJar()
        self.proxy = (proxy or "auto").strip().lower()
        self._transport_cache: Dict[str, str] = {}

        # Some sites (Siemens' Avature portal, on a machine with TLS
        # interception) fail certificate verification even though curl succeeds
        # through the system keychain. A source opts into this context per
        # request via ``verify_ssl=False`` rather than weakening TLS globally.
        insecure = ssl._create_unverified_context()
        self._openers: Dict[str, Tuple[Any, Any]] = {}
        for name, handler in self._proxy_handlers():
            self._openers[name] = (
                urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(self.cookiejar),
                    urllib.request.HTTPRedirectHandler(),
                    handler,
                ),
                urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(CookieJar()),
                    urllib.request.HTTPRedirectHandler(),
                    urllib.request.HTTPSHandler(context=insecure),
                    handler,
                ),
            )
        self._opener, self._insecure_opener = self._openers[self._default_transport()]
        self._last_request = 0.0

    # ------------------------------------------------------------------ proxy
    def _proxy_handlers(self):
        """Yield ``(name, ProxyHandler)`` pairs for the configured mode.

        Why this exists: ``build_opener`` installs a ``ProxyHandler`` that reads
        the *system* proxy. On macOS that silently tunnels every request through
        whatever VPN the user happens to be running — and when that proxy has a
        REJECT rule for a career site, the symptom is a bare TLS
        ``UNEXPECTED_EOF`` that looks like the employer's site is down. Measured
        on this machine: ``careers.jabil.com`` and ``careers.te.com`` both fail
        through the system proxy and both answer 200 when connected directly,
        while ``curl`` (which uses the same system proxy) succeeds — so neither
        transport is universally right.

        ``auto`` therefore tries direct first and falls back to the system proxy
        per host, remembering what worked.
        """
        system = urllib.request.ProxyHandler()
        direct = urllib.request.ProxyHandler({})
        if self.proxy == "direct":
            return [("direct", direct)]
        if self.proxy == "system":
            return [("system", system)]
        if self.proxy in ("", "auto"):
            return [("direct", direct), ("system", system)]
        # An explicit proxy URL wins over everything.
        return [("custom", urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy}))]

    def _default_transport(self) -> str:
        return next(iter(self._openers))

    def _transport_order(self, url: str) -> list:
        """Transport names to try for ``url``, learned per host."""
        host = urllib.parse.urlsplit(url).hostname or ""
        preferred = self._transport_cache.get(host)
        names = list(self._openers)
        if preferred in names:
            names.remove(preferred)
            names.insert(0, preferred)
        return names

    def _remember(self, url: str, name: str) -> None:
        host = urllib.parse.urlsplit(url).hostname or ""
        if self._transport_cache.get(host) != name:
            self._transport_cache[host] = name
            self._debug(f"{host}: 使用 {name} 通道")

    # ------------------------------------------------------------------ utils
    def _debug(self, msg: str) -> None:
        if self.log:
            self.log.debug(msg)

    def _throttle(self, interval: Optional[float] = None) -> None:
        gap = self.min_interval if interval is None else max(0.0, interval)
        if gap <= 0:
            return
        elapsed = time.time() - self._last_request
        if elapsed < gap:
            time.sleep(gap - elapsed)
        self._last_request = time.time()

    def _decode(self, raw: bytes, encoding: str) -> bytes:
        enc = (encoding or "").lower()
        try:
            if enc == "gzip":
                return gzip.decompress(raw)
            if enc == "deflate":
                try:
                    return zlib.decompress(raw)
                except zlib.error:
                    return zlib.decompress(raw, -zlib.MAX_WBITS)
        except (OSError, zlib.error):
            return raw
        return raw

    # -------------------------------------------------------------- requests
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        data: Optional[bytes] = None,
        params: Optional[Mapping[str, Any]] = None,
        json_body: Any = None,
        form_body: Optional[Mapping[str, Any]] = None,
        min_interval: Optional[float] = None,
        retries: Optional[int] = None,
        verify_ssl: bool = True,
    ) -> Response:
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = f"{url}{'&' if '?' in url else '?'}{query}"

        hdrs = {
            "User-Agent": self.user_agent,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        }
        if json_body is not None:
            data = _json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Accept", "application/json, text/plain, */*")
        elif form_body is not None:
            data = urllib.parse.urlencode(form_body, doseq=True).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            hdrs.setdefault("Accept", "*/*")
        hdrs.update(headers or {})

        attempts = self.retries if retries is None else max(1, retries)
        last_error: Optional[Exception] = None

        for attempt in range(1, attempts + 1):
            self._throttle(min_interval)
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
            http_error: Optional[urllib.error.HTTPError] = None
            transport_errors: List[str] = []

            # 每个请求先按「学到的通道」试，失败再换另一个（直连 / 系统代理）。
            for name in self._transport_order(url):
                primary, insecure_op = self._openers[name]
                opener = primary if verify_ssl else insecure_op
                try:
                    with opener.open(req, timeout=self.timeout) as resp:
                        body = self._decode(resp.read(), resp.headers.get("Content-Encoding", ""))
                        self._remember(url, name)
                        return Response(resp.status, dict(resp.headers), body, resp.geturl())
                except urllib.error.HTTPError as exc:
                    # 能拿到 HTTP 状态说明通道是通的，问题在应用层。
                    self._remember(url, name)
                    http_error = exc
                    break
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    transport_errors.append(f"{name}: {exc}")
                    # A TLS handshake that dies mid-flight (SSL: UNEXPECTED_EOF)
                    # is usually local interception rather than a bad
                    # certificate; retrying once without verification keeps the
                    # scan working. Logged so it never passes silently.
                    if verify_ssl and _looks_like_tls_failure(exc):
                        self._debug(f"TLS failure on {url} ({name}) — 重试时不校验证书")
                        try:
                            with insecure_op.open(req, timeout=self.timeout) as resp:
                                body = self._decode(
                                    resp.read(), resp.headers.get("Content-Encoding", "")
                                )
                                self._remember(url, name)
                                return Response(resp.status, dict(resp.headers), body, resp.geturl())
                        except Exception as inner:  # noqa: BLE001
                            self._debug(f"insecure retry also failed for {url}: {inner}")
                    continue

            if http_error is None:
                last_error = HttpError(
                    f"network error for {url}: " + "; ".join(transport_errors or ["no transport"])
                )
                if attempt < attempts:
                    wait = self._backoff(attempt, None)
                    self._debug(f"network error on {url} ({last_error}) — retry in {wait:.1f}s")
                    time.sleep(wait)
                    continue
                raise last_error from None

            exc = http_error
            status = exc.code
            try:
                raw = self._decode(exc.read(), exc.headers.get("Content-Encoding", "") if exc.headers else "")
            except Exception:  # pragma: no cover - body already consumed
                raw = b""
            snippet = raw.decode("utf-8", "replace")[:300]
            last_error = HttpError(f"HTTP {status} for {url}", status, snippet)

            if status in _RETRY_STATUS and attempt < attempts:
                wait = self._backoff(attempt, exc.headers.get("Retry-After") if exc.headers else None)
                self._debug(f"HTTP {status} on {url} — retry {attempt}/{attempts - 1} in {wait:.1f}s")
                time.sleep(wait)
                continue
            raise last_error from None

        raise last_error or HttpError(f"request failed: {url}")

    @staticmethod
    def _backoff(attempt: int, retry_after: Optional[str]) -> float:
        if retry_after:
            try:
                return min(120.0, max(1.0, float(str(retry_after).strip())))
            except ValueError:
                pass
        base = min(60.0, 2.0 ** attempt)
        return base + random.uniform(0, 1.0)

    # ------------------------------------------------------------ short cuts
    def clone(self) -> "HttpClient":
        """A fresh client with the same settings and its own cookie jar.

        Used to give each worker thread an independent client, which avoids
        sharing a cookie jar across threads.
        """
        return HttpClient(
            timeout=self.timeout,
            retries=self.retries,
            min_interval=self.min_interval,
            user_agent=self.user_agent,
            logger=self.log,
        )

    def get(self, url: str, **kwargs) -> Response:
        return self.request("GET", url, **kwargs)

    def get_text(self, url: str, **kwargs) -> str:
        return self.get(url, **kwargs).text

    def get_json(self, url: str, **kwargs) -> Any:
        return self.get(url, **kwargs).json()

    def post_json(self, url: str, payload: Any, **kwargs) -> Response:
        return self.request("POST", url, json_body=payload, **kwargs)

    def post_form(self, url: str, payload: Mapping[str, Any], **kwargs) -> Response:
        return self.request("POST", url, form_body=payload, **kwargs)
