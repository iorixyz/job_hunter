#!/usr/bin/env python3
"""Register a new source across every place that must know about it.

Adding a source touches six files; forgetting one produces a silent failure
(a missing company name renders as the raw source id, a missing label drops the
column). This script does all six consistently, and is idempotent.

Usage::

    python3 scripts/add_source.py <name> <ClassName> <Label> <Company> \\
        [--import-module MODULE] [--defaults k=v ...] [--order N]
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PY = os.path.join(ROOT, "jobseeker", "config.py")
CONFIG_JSON = os.path.join(ROOT, "config.json")
MODELS_PY = os.path.join(ROOT, "jobseeker", "models.py")
REPORT_PY = os.path.join(ROOT, "jobseeker", "report.py")
STORE_PY = os.path.join(ROOT, "jobseeker", "store.py")
INIT_PY = os.path.join(ROOT, "jobseeker", "scrapers", "__init__.py")

ORDER_RE = re.compile(r'order = \{[^}]*\}')


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def register(name, cls, label, company, import_module, defaults, order=None):
    changed = []

    # 1) scrapers/__init__.py — import + SCRAPERS entry
    src = _read(INIT_PY)
    touched = False
    if f"import {cls}" not in src and f"import {cls}," not in src and f", {cls}" not in src:
        lines = src.splitlines(keepends=True)
        last = max(i for i, ln in enumerate(lines) if ln.startswith("from ."))
        lines.insert(last + 1, f"from .{import_module} import {cls}\n")
        src = "".join(lines)
        touched = True
    # The SCRAPERS entry is a separate concern from the import: a class can be
    # imported (e.g. added to an existing import line) yet never registered.
    if f'"{name}":' not in src.split("SCRAPERS")[-1]:
        marker = "\n}\n"
        idx = src.rfind(marker)
        if idx != -1:
            src = src[:idx] + f'\n    "{name}": {cls},' + src[idx:]
            touched = True
    if touched:
        _write(INIT_PY, src)
        changed.append("scrapers/__init__.py")

    # 2) models.py — company display name
    src = _read(MODELS_PY)
    if f'"{name}":' not in src.split("_COMPANY_NAMES = {")[1].split("}")[0]:
        block = src.split("_COMPANY_NAMES = {")[1].split("}")[0]
        src = src.replace(
            "_COMPANY_NAMES = {" + block + "}",
            "_COMPANY_NAMES = {" + block + f'    "{name}": "{company}",\n' + "}",
            1,
        )
        _write(MODELS_PY, src)
        changed.append("models.py")

    # 3) report.py — SOURCE_LABELS + every "order = [...]" list.
    # Insert by line to avoid the newline-eating bug this had before, and anchor
    # on "\nSOURCE_LABELS = {" so it can never match "_MATCH_SOURCE_LABELS".
    lines = _read(REPORT_PY).splitlines(keepends=True)
    label_idx = next(
        (i for i, ln in enumerate(lines) if ln.startswith("SOURCE_LABELS = {")), None
    )
    if label_idx is not None:
        end = next(
            (i for i in range(label_idx + 1, len(lines)) if lines[i].startswith("}")),
            None,
        )
        if end is not None and not any(
            lines[i].strip().startswith(f'"{name}":') for i in range(label_idx, end)
        ):
            lines.insert(end, f'    "{name}": "{label}",\n')
    # Refresh order lists (they now sit after the labels block).
    text = "".join(lines)
    text = re.sub(r'(order = \[[^\]]*)\]', lambda m: m.group(1) + f', "{name}"]', text)
    _write(REPORT_PY, text)
    changed.append("report.py")

    # 4) store.py — tie-break order dict
    src = _read(STORE_PY)
    match = re.search(r'order = \{[^}]*\}', src)
    if match and f'"{name}":' not in match.group(0):
        entries = re.findall(r'"([a-z0-9_]+)":\s*(\d+)', match.group(0))
        nxt = max((int(v) for _, v in entries), default=-1) + 1
        if order is not None:
            nxt = order
        rebuilt = "order = {" + "".join(
            f'"{k}": {v}, ' for k, v in entries
        ) + f'"{name}": {nxt}' + "}"
        src = src.replace(match.group(0), rebuilt, 1)
        _write(STORE_PY, src)
        changed.append("store.py")

    # 5) config.py — default_sources entry (Python literals!)
    src = _read(CONFIG_PY)
    if f'"{name}": {{' not in src:
        lines = ["        \"%s\": {\n" % name]
        for key, value in defaults.items():
            lines.append(f"            \"{key}\": {value!r},\n")
        lines.append("        },\n")
        src = src.replace("        \"apple\": {", "".join(lines) + "        \"apple\": {", 1)
        _write(CONFIG_PY, src)
        changed.append("config.py")

    # 6) config.json
    data = json.load(open(CONFIG_JSON), object_pairs_hook=collections.OrderedDict)
    if name not in data.get("sources", {}):
        data.setdefault("sources", collections.OrderedDict())[name] = collections.OrderedDict(defaults)
        with open(CONFIG_JSON, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        changed.append("config.json")

    print(f"  ✓ {name} ({label}) -> {', '.join(changed) if changed else '已存在，无改动'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("cls")
    ap.add_argument("label")
    ap.add_argument("company")
    ap.add_argument("--import-module", default=None)
    ap.add_argument("--defaults", nargs="*", default=["enabled=True", "source_deadline=240"])
    ap.add_argument("--order", type=int, default=None)
    args = ap.parse_args()

    defaults = collections.OrderedDict()
    for item in args.defaults:
        key, _, raw = item.partition("=")
        if raw in ("True", "False"):
            # Python-style booleans must not become the *string* "True".
            defaults[key] = raw == "True"
            continue
        try:
            defaults[key] = json.loads(raw)
        except json.JSONDecodeError:
            defaults[key] = raw

    register(
        args.name,
        args.cls,
        args.label,
        args.company,
        args.import_module or args.name,
        defaults,
        args.order,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
