#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公共约定、board CLI 封装、导出与文本/键工具。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover
    pass

LAYERS = ("fact", "concept", "relation", "rule")
PAGE_SIZE = 500
MAX_BATCH = 100
TEXT_LINK_THRESHOLD = 0.5
SIMILARITY_THRESHOLD = 0.55
SOURCE_WEIGHT_BONUS = 0.1


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


class BoardError(RuntimeError):
    pass


class BoardCli:
    def __init__(self, cmd: str):
        self.cmd = cmd
        self.dry_seq = 0

    def run(self, args: list[str], timeout: int = 900):
        try:
            p = subprocess.run([self.cmd] + args, capture_output=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise BoardError(
                f"找不到 board CLI（{self.cmd!r}）：用 --board-cmd 指定可执行文件，或设置环境变量 BOARD_CMD"
            ) from exc
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
        return p.returncode, out, err

    def json(self, args: list[str], timeout: int = 900):
        rc, out, err = self.run(args, timeout)
        if rc != 0:
            raise BoardError(f"board {' '.join(args[:3])} 失败 (exit {rc}): {(err or out)[:1500]}")
        try:
            return json.loads(out)
        except Exception as exc:
            raise BoardError(f"board 输出不是合法 JSON: {out[:500]} / stderr: {err[:500]}") from exc


def load_json(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


EXPORT_RETRY = 3


def export_board(cli: BoardCli, board_id: str) -> dict:
    """分页导出知识图谱，只保留 active 条目。

    看板若在分页期间被后台重写（如写入触发知识合成），页序可能漂移，表现为同一
    knowledgeId 跨页重复、另一些条目被跳过；此时按 id 去重并核对服务端 stats.total，
    不一致就整轮重试，避免 verify 误报或 target_before 失真。
    """
    last = None
    for attempt in range(1, EXPORT_RETRY + 1):
        first = cli.json([
            "knowledge", "-b", board_id, "--layer", "all",
            "--page", "1", "--page-size", str(PAGE_SIZE), "--json",
        ])["data"]
        items: list[dict] = []
        seen: set = set()
        dup = False

        def take(data: dict) -> None:
            nonlocal dup
            for it in data.get("items") or []:
                if it.get("status") not in (None, "active"):
                    continue
                kid = it.get("knowledgeId")
                if kid in seen:
                    dup = True
                    continue
                seen.add(kid)
                items.append(it)

        take(first)
        total_pages = int(first.get("totalPages") or 1)
        for page in range(2, total_pages + 1):
            data = cli.json([
                "knowledge", "-b", board_id, "--layer", "all",
                "--page", str(page), "--page-size", str(PAGE_SIZE), "--json",
            ])["data"]
            take(data)
        stats = first.get("stats") or {}
        total = stats.get("total")
        if not dup and (total is None or len(items) == int(total)):
            return {
                "boardId": first.get("boardId", board_id),
                "generatedAt": first.get("generatedAt"),
                "stats": first.get("stats"),
                "items": items,
            }
        last = (f"分页导出不一致：去重后 {len(items)} 条，stats.total={total}，"
                f"存在跨页重复={dup}")
        log(f"export 第 {attempt} 次不一致：{last}；{('重试' if attempt < EXPORT_RETRY else '放弃')}")
        if attempt < EXPORT_RETRY:
            time.sleep(1)
    raise BoardError(f"导出看板 {board_id} 失败：{last}")


def group(items: list[dict]) -> dict[str, list[dict]]:
    g: dict[str, list[dict]] = {layer: [] for layer in LAYERS}
    for it in items:
        if it.get("layer") in g:
            g[it["layer"]].append(it)
    return g


def uniq(seq):
    seen = set()
    out = []
    for x in seq:
        if x is None or x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def mapped_facts(ids, fact_map: dict) -> list:
    return uniq([fact_map.get(str(x)) for x in (ids or []) if fact_map.get(str(x)) is not None])


_PAREN_RE = re.compile(r"[（(][^（）()]*[)）]")


def strip_parens(name: str) -> str:
    return _PAREN_RE.sub("", name or "").strip()


def tokens(text: str) -> set[str]:
    t = (text or "").lower()
    toks = set(re.findall(r"[a-z0-9]{2,}", t))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", t):
        if len(chunk) == 1:
            toks.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                toks.add(chunk[i:i + 2])
    return toks


def resource_ids(item: dict) -> set[str]:
    out = set()
    for s in item.get("sources") or []:
        sid = s.get("sourceId")
        if sid is None:
            sid = s.get("resourceId")
        if sid is not None:
            out.add(str(sid))
    return out


def fetch_board_resources(cli: BoardCli, board_id: str) -> dict[str, dict]:
    """读取看板资源目录（board ls），用于按来源 snippet 所在目录/文档名补链接。"""
    d = cli.json(["ls", "-b", board_id, "--json"])
    resources = d.get("resources") if isinstance(d, dict) else None
    if resources is None and isinstance(d, dict) and isinstance(d.get("data"), dict):
        resources = d["data"].get("resources")
    return {str(r["id"]): r for r in (resources or [])
            if isinstance(r, dict) and r.get("id") is not None}


def fact_text(item: dict) -> str:
    md = item.get("metadata") or {}
    parts = [item.get("name") or "", item.get("description") or ""]
    for key in ("subject", "predicate", "object", "scope", "rationale", "comparisonSummary"):
        v = md.get(key)
        if isinstance(v, str) and v:
            parts.append(v)
    return " ".join(parts)


def concept_text(item: dict) -> str:
    md = item.get("metadata") or {}
    parts = [item.get("name") or "", item.get("description") or "", md.get("category") or ""]
    parts.extend(str(a) for a in (md.get("aliases") or []))
    return " ".join(p for p in parts if p)


def clean_fact_sources(item: dict) -> list[dict]:
    out = []
    for s in item.get("sources") or []:
        st, sid = s.get("sourceType"), s.get("sourceId")
        if not st or sid is None:
            continue
        src = {"sourceType": st, "sourceId": str(sid)}
        if s.get("excerpt"):
            src["excerpt"] = s["excerpt"]
        out.append(src)
    return out[:20]


def build_fact_item(f: dict) -> dict:
    md = dict(f.get("metadata") or {})
    md.setdefault("epistemicStatus", "claimed")
    return {
        "operation": "upsert",
        "layer": "fact",
        "name": f["name"],
        "description": f.get("description") or "",
        "metadata": md,
        "confidence": f.get("confidence", 0.7),
        "sources": clean_fact_sources(f),
    }


def chunks(lst: list, n: int = MAX_BATCH):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def rel_key(name: str, src_id, dst_id, rtype) -> tuple:
    return (name or "", str(src_id), str(dst_id), str(rtype))


def rule_key(name: str, concept_ids, pattern) -> tuple:
    return (name or "", tuple(sorted(str(x) for x in (concept_ids or []))), str(pattern or ""))
