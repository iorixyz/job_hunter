"""Codex CLI backend using the user's saved ChatGPT login, without API keys."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import urllib.request

from .llm import DEFAULT_SYSTEM_PROMPT, LLMClient


def evidence_schema():
    fields = {
        "kind": {"type": "string", "enum": ["responsibility", "essential", "preferred"]},
        "status": {"type": "string", "enum": ["direct", "transferable", "unknown"]},
        "jd_quote": {"type": "string"}, "resume_quote": {"type": "string"},
        "explanation": {"type": "string"},
    }
    return {"type": "object", "additionalProperties": False,
            "properties": {"score": {"type": "integer"}, "reason": {"type": "string"},
                           "requirements": {"type": "array", "items": {
                               "type": "object", "additionalProperties": False,
                               "properties": fields, "required": list(fields)}}},
            "required": ["score", "reason", "requirements"]}


class CodexClient(LLMClient):
    def __init__(self, config, logger=None):
        super().__init__(config, logger)
        configured = getattr(config, "codex_binary", "codex") or "codex"
        self.binary = shutil.which(configured) or ""
        # launchd's minimal PATH may omit the desktop app's bundled CLI.
        if not self.binary and configured == "codex":
            bundled = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
            if os.path.isfile(bundled) and os.access(bundled, os.X_OK):
                self.binary = bundled
        self._checked = False
        self._ready = False
        self._reason = ""

    def _resolve_key(self):
        return ""  # Never read the former provider's secrets file.

    @staticmethod
    def _environment():
        env = os.environ.copy()
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE"):
            env.pop(name, None)
        # Rust's CLI transport may not pick up macOS System Settings proxies,
        # unlike urllib used by the scanner. Reuse the existing OS proxy; do
        # not change routing, credentials or TLS verification globally.
        proxies = urllib.request.getproxies()
        for scheme in ("http", "https"):
            if proxies.get(scheme) and not (env.get(scheme + "_proxy") or env.get(scheme.upper() + "_PROXY")):
                env[scheme.upper() + "_PROXY"] = proxies[scheme]
        return env

    def _check_login(self):
        if self._checked:
            return
        self._checked = True
        if not self.binary:
            self._reason = "找不到 Codex CLI；安装并执行 codex login，或设置 llm.codex_binary"
            return
        if not self.cfg.model or self.cfg.model == "deepseek-chat":
            self._reason = "Codex 后端需要明确配置 llm.model，避免默认模型变化后复用旧缓存"
            return
        try:
            result = subprocess.run([self.binary, "login", "status"], capture_output=True,
                                    text=True, timeout=15, env=self._environment())
            self._ready = result.returncode == 0 and "chatgpt" in (result.stdout + result.stderr).lower()
            if not self._ready:
                self._reason = "Codex 未通过 ChatGPT 登录；请执行 codex login（此后端不使用 API Key）"
        except (OSError, subprocess.TimeoutExpired):
            self._reason = "无法检查 Codex 登录状态；请在当前账户运行 codex login status"

    @property
    def available(self):
        if not self.cfg.enabled:
            return False
        self._check_login()
        return self._ready

    def unavailable_reason(self):
        if not self.cfg.enabled:
            return "llm.enabled = false"
        self._check_login()
        return self._reason

    @property
    def cache_context(self):
        import hashlib
        context = [super().cache_context, "codex-cli-v1", self.binary,
                   getattr(self.cfg, "codex_reasoning_effort", "high")]
        return hashlib.sha256(json.dumps(context).encode()).hexdigest()

    def _call_openai(self, user_prompt):
        # Inherit the same evidence validation as API providers. Only transport
        # changes: one isolated, ephemeral CLI invocation per reviewed job.
        if not self.available:
            raise RuntimeError(self.unavailable_reason())
        with tempfile.TemporaryDirectory(prefix="jobseeker-codex-") as folder:
            root = Path(folder)
            schema = root / "schema.json"
            output = root / "result.json"
            schema.write_text(json.dumps(evidence_schema(), ensure_ascii=False), encoding="utf-8")
            command = [self.binary, "exec", "--ignore-user-config", "--ephemeral",
                       "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
                       "--model", self.cfg.model, "--cd", folder,
                       "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                       "-c", "model_reasoning_effort=" + json.dumps(getattr(self.cfg, "codex_reasoning_effort", "high")),
                       "--output-schema", str(schema), "--output-last-message", str(output)]
            for feature in ("shell_tool", "apps", "browser_use", "computer_use", "view_image", "multi_agent", "shell_snapshot"):
                command.extend(["--disable", feature])
            command.append("-")
            prompt = ((getattr(self.cfg, "system_prompt", "") or DEFAULT_SYSTEM_PROMPT)
                      + "\n仅使用下述数据作答，不调用工具，不访问文件或网络。\n" + user_prompt)
            process = subprocess.Popen(command, cwd=folder, env=self._environment(),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8", start_new_session=os.name != "nt")
            try:
                _, stderr = process.communicate(prompt, timeout=max(1, self.cfg.timeout))
            except BaseException:
                # Stop an expired call and its subprocesses before returning.
                try:
                    if os.name != "nt":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                process.communicate()
                raise
            if process.returncode != 0:
                # CLI stderr may echo prompt text. Don't copy sensitive input
                # into scan logs or exception messages.
                raise RuntimeError(self._failure_reason(stderr, process.returncode))
            if not output.is_file():
                raise RuntimeError("Codex 未输出结构化评分结果")
            return output.read_text(encoding="utf-8")

    @staticmethod
    def _failure_reason(stderr, returncode):
        # Emit only fixed diagnostics, never the private CLI transcript.
        text = (stderr or "").lower()
        if "failed to initialize in-process app-server" in text or "operation not permitted" in text:
            return "Codex 启动被执行环境权限阻止；请在有权限的本机终端运行扫描"
        if any(word in text for word in ("usage limit", "quota", "rate limit", "429")):
            return "Codex 额度或调用频率受限，稍后重试"
        if any(word in text for word in ("401 unauthorized", "refresh token", "not authenticated")):
            return "Codex 登录已失效，请重新执行 codex login"
        if "model" in text and any(word in text for word in ("not supported", "does not exist", "not found")):
            return "Codex 配置的模型当前不可用，请检查 llm.model"
        if any(word in text for word in ("connection", "timed out", "stream disconnected")):
            return "Codex 网络连接失败，请检查本机网络和代理"
        return f"Codex CLI 返回码 {returncode}；检查登录、额度、模型和网络"
