"""Resume loading.

The scanner must run unattended from a scheduler, so resume text is extracted
with the standard library only (a ``.docx`` is just a ZIP containing
``word/document.xml``) and cached as plain text. That keeps ``python-docx`` off
the runtime dependency list while still supporting the format the user keeps
their resume in.
"""

from __future__ import annotations

import os
import hashlib
import re
import zipfile
import tempfile
from typing import List, Optional
from xml.etree import ElementTree as ET

WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

SUPPORTED_SUFFIXES = (".docx", ".txt", ".md", ".text")


class ResumeError(RuntimeError):
    pass


def extract_docx_text(path: str) -> str:
    """Pull paragraph text out of a ``.docx`` using only the standard library."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            parts = [n for n in ("word/document.xml", "word/header1.xml", "word/footer1.xml") if n in names]
            if "word/document.xml" not in names:
                raise ResumeError(f"{path} 不是有效的 docx（缺少 word/document.xml）")
            chunks: List[str] = []
            for part in parts:
                root = ET.fromstring(archive.read(part))
                for para in root.iter(f"{WORD_NS}p"):
                    text = "".join(node.text or "" for node in para.iter(f"{WORD_NS}t")).strip()
                    if text:
                        chunks.append(text)
            return "\n".join(chunks)
    except zipfile.BadZipFile as exc:
        raise ResumeError(f"{path} 不是有效的 docx 文件: {exc}") from exc
    except ET.ParseError as exc:
        raise ResumeError(f"{path} 的 XML 解析失败: {exc}") from exc


def extract_text(path: str) -> str:
    """Extract plain text from a supported resume file."""
    if not os.path.exists(path):
        raise ResumeError(f"找不到简历文件: {path}")

    suffix = os.path.splitext(path)[1].lower()
    if suffix == ".docx":
        return extract_docx_text(path)
    if suffix in (".txt", ".md", ".text"):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    if suffix == ".pdf":
        raise ResumeError(
            "不支持直接读取 PDF。请先转成 docx 或纯文本，例如:\n"
            f"    python3 -c \"import docx\"  # 或\n"
            f"    textutil -convert docx {path} -output resume/resume.docx"
        )
    if suffix in (".doc",):
        raise ResumeError(
            f"不支持旧版 .doc 格式。请先转换:\n    textutil -convert docx {path} -output resume/resume.docx"
        )
    raise ResumeError(f"不支持的简历格式: {suffix}（支持 {', '.join(SUPPORTED_SUFFIXES)}）")


def normalise(text: str) -> str:
    """Collapse whitespace so keyword matching is not affected by layout."""
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _ensure_resume_text(
    text_path: str,
    source_path: Optional[str] = None,
    force: bool = False,
    logger=None,
) -> Optional[str]:
    """Return the cached resume text, extracting it from ``source_path`` if needed.

    Returns ``None`` (instead of raising) when no resume is available, so a
    missing resume degrades to "no match column" rather than failing the scan.
    """
    have_text = os.path.exists(text_path)
    have_source = bool(source_path) and os.path.exists(source_path or "")
    source_fingerprint = ""
    fingerprint_path = text_path + ".source.sha256"
    if have_source:
        if os.path.abspath(source_path) == os.path.abspath(text_path):
            return normalise(extract_text(source_path))
        with open(source_path, "rb") as stream:
            source_fingerprint = hashlib.sha256(stream.read()).hexdigest()
        source_fingerprint = os.path.abspath(source_path) + "\n" + source_fingerprint
        try:
            with open(fingerprint_path, encoding="utf-8") as stream:
                known_fingerprint = stream.read()
        except OSError:
            known_fingerprint = ""
        if known_fingerprint != source_fingerprint:
            force = True

    if have_text and not force:
        # Re-extract when the source document is newer than the cached text.
        if have_source and os.path.getmtime(source_path) > os.path.getmtime(text_path):
            pass  # fall through and refresh
        else:
            if source_path and not have_source and logger:
                # The cache is keeping matching alive, but the configured resume
                # is gone (renamed, moved, or a stale path in config.json).
                # Warning here is the difference between "silently scoring every
                # job against an old resume" and noticing it.
                logger.warning(
                    "简历文件不存在: %s —— 本次沿用缓存 %s。"
                    "如果这不是你想要的简历，请更新 config.json 的 resume.source_path",
                    source_path, text_path,
                )
            with open(text_path, "r", encoding="utf-8", errors="replace") as fh:
                cached = normalise(fh.read())
                if cached:
                    return cached

    if not have_source:
        if have_text:
            with open(text_path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        if logger:
            logger.warning("未找到简历（既无 %s 也无 %s），本次跳过匹配度计算", text_path, source_path)
        return None

    text = normalise(extract_text(source_path))
    if not text:
        raise ResumeError("简历源文件内容为空，保留原有缓存")

    os.makedirs(os.path.dirname(text_path) or ".", exist_ok=True)
    _atomic_text(text_path, text)
    if source_fingerprint:
        _atomic_text(fingerprint_path, source_fingerprint)
    if logger:
        logger.info("已从 %s 提取简历文本 -> %s (%d 字)", source_path, text_path, len(text))
    return text


def _atomic_text(path, text):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(path) or ".",
                                         delete=False) as stream:
            temporary = stream.name
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def ensure_resume_text(text_path, source_path=None, force=False, logger=None):
    """Load the configured resume; retain a readable cache on source failure."""
    try:
        result = _ensure_resume_text(text_path, source_path, force, logger)
        return normalise(result) if result and result.strip() else None
    except (OSError, ResumeError) as exc:
        if logger:
            logger.warning("简历读取或缓存更新失败: %s", exc)
        try:
            cached = normalise(extract_text(text_path))
        except (OSError, ResumeError):
            cached = ""
        if cached and logger:
            logger.warning("本次匹配沿用简历缓存 %s，请检查源文件 %s", text_path, source_path)
        return cached or None
