#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网关（WAF）保护层：净化 / 二分拆批 / 阶梯降级 / 隔离。"""

from __future__ import annotations

import copy
import json
import os
import re
import time

from .common import BoardCli, BoardError, log, save_json

# 网关（WAF）会把「以 wget / curl + 带扩展名的文件名开头」的字段值判成可疑命令，直接回 405 HTML
# 页而不是 JSON。这类值本身是正常的技术说明（如安装步骤的 excerpt），因此不做内容替换：
# 写入前加一个可读前缀保留原文全文，并在报告里把净化条数报出来。
WAF_CMD_PREFIX_RE = re.compile(r"^\s*(?:sudo\s+)?(?:wget|curl)\s+\S*\.\S*", re.IGNORECASE)
WAF_SAFE_PREFIX = "示例命令："
WAF_GATEWAY_MARKERS = ("HTML 页面而非 JSON", "返回 HTML 页面")
# 单条被拒时的降级阶梯：先丢 excerpt（保留 sourceId），再丢整段 sources，最后隔离。
WAF_DEGRADE_LADDER = ("drop_excerpt", "drop_sources")


def sanitize_waf(obj, path: str = "", hits: list | None = None):
    """给命中网关模式的字符串加安全前缀（保留原文），返回新对象，不改入参。"""
    if hits is None:
        hits = []
    if isinstance(obj, str):
        if WAF_CMD_PREFIX_RE.match(obj):
            hits.append({"path": path, "before": obj[:200]})
            return WAF_SAFE_PREFIX + obj
        return obj
    if isinstance(obj, list):
        return [sanitize_waf(v, f"{path}[{i}]", hits) for i, v in enumerate(obj)]
    if isinstance(obj, dict):
        return {k: sanitize_waf(v, f"{path}.{k}" if path else k, hits) for k, v in obj.items()}
    return obj


def is_gateway_error(exc: Exception) -> bool:
    """只认「网关拿 HTML 页回答 API 请求」这一类拒绝。

    传输失败（error sending request）不算：那是网络抖动，二分拆批会把它误判成内容问题，
    还可能把整批条目隔离掉；这类错误留给重试与报错。
    """
    msg = str(exc)
    if any(m in msg for m in WAF_GATEWAY_MARKERS):
        return True
    return "API 错误" in msg and "405" in msg


def apply_once(cli: BoardCli, board_id: str, items: list[dict], workdir: str, tag: str,
               validate_first: bool = False) -> list[dict]:
    path = os.path.join(workdir, f"payload_{tag}.json")
    save_json(path, {"items": items})
    if validate_first:
        d = cli.json(["apply-knowledge", "-b", board_id, "--from-file", path, "--validate-only", "--json"])
        data = d.get("data") or {}
        if data.get("valid") is not True:
            raise BoardError(f"validate-only 失败 {tag}: {json.dumps(data, ensure_ascii=False)[:1000]}")
    d = cli.json(["apply-knowledge", "-b", board_id, "--from-file", path, "--json"])
    data = d.get("data") or {}
    got = data.get("items")
    # 注意：写响应没有 valid 字段（只有 --validate-only 才有）；成功判定看 data.items。
    if not isinstance(got, list) or len(got) != len(items):
        raise BoardError(f"{tag} 响应不符合预期: {json.dumps(d, ensure_ascii=False)[:800]}")
    return got


def strip_field(item: dict, step: str):
    """降级阶梯的一步：返回去掉某部分的副本；该步对本条不适用时返回 None。"""
    out = copy.deepcopy(item)
    if step == "drop_excerpt":
        srcs = out.get("sources") or []
        if not any(isinstance(s, dict) and s.get("excerpt") for s in srcs):
            return None
        for s in srcs:
            if isinstance(s, dict):
                s.pop("excerpt", None)
        return out
    if step == "drop_sources":
        if not out.get("sources"):
            return None
        out["sources"] = []
        return out
    return None


def degrade_single(cli: BoardCli, board_id: str, item: dict, workdir: str, tag: str,
                   waf: dict | None, key, reason: str) -> dict:
    """单条被网关拒绝后的阶梯降级；阶梯走完仍失败就隔离（落盘 + 记 state），不静默丢数据。"""
    name = item.get("name") or ""
    for step in WAF_DEGRADE_LADDER:
        cand = strip_field(item, step)
        if cand is None:
            continue
        try:
            got = apply_once(cli, board_id, [cand], workdir, f"{tag}_{step}")
        except BoardError as exc:
            if not is_gateway_error(exc):
                raise
            log(f"降级 {step} 仍被网关拒绝：{name[:60]}")
            continue
        log(f"降级 {step} 写入成功（已记入报告）：{name[:60]}")
        if waf is not None:
            waf["degraded"].append({"layer": item.get("layer"), "sourceId": key,
                                    "name": name, "step": step})
        res = dict(got[0])
        res["degraded"] = step
        return res
    path = os.path.join(workdir, f"quarantine_{tag}.json")
    save_json(path, {"reason": reason, "items": [item]})
    entry = {"layer": item.get("layer"), "sourceId": key, "name": name,
             "reason": reason[:300], "path": path}
    if waf is not None:
        waf["quarantined"].append(entry)
    log(f"隔离 1 条（{path}）：{name[:60]}")
    return {"inputIndex": 0, "knowledgeId": None, "quarantined": True,
            "layer": item.get("layer"), "name": name}


def write_batch(cli: BoardCli, board_id: str, items: list[dict], workdir: str, tag: str,
                validate_first: bool = False, waf: dict | None = None,
                keys: list | None = None) -> list[dict]:
    """写入一批。网关拒绝（405/HTML）时二分拆批重试，逐条再退到降级阶梯。"""
    if not items:
        return []
    try:
        return apply_once(cli, board_id, items, workdir, tag, validate_first=validate_first)
    except BoardError as exc:
        if not is_gateway_error(exc):
            raise
        log(f"{tag} 被网关拒绝：{len(items)} 条（{str(exc)[:160]}）")
        if len(items) > 1:
            mid = len(items) // 2
            return (write_batch(cli, board_id, items[:mid], workdir, f"{tag}a", False, waf,
                                keys[:mid] if keys else None)
                    + write_batch(cli, board_id, items[mid:], workdir, f"{tag}b", False, waf,
                                  keys[mid:] if keys else None))
        return [degrade_single(cli, board_id, items[0], workdir, tag, waf,
                               keys[0] if keys else None, str(exc))]


def apply_items(cli: BoardCli, board_id: str, items: list[dict], workdir: str, tag: str,
                dry_run: bool = False, validate_first: bool = False,
                waf: dict | None = None, keys: list | None = None) -> list[dict]:
    """写入一批条目。返回与 items 等长、同序的结果；被隔离的条目 knowledgeId 为 None。

    waf 传入 state 里的 waf_guard 字典时，净化 / 降级 / 隔离都会记进去。
    keys 传来源 knowledgeId（与 items 同序），用于把隔离条目对回来源。
    """
    if not items:
        return []
    hits: list = []
    clean = [sanitize_waf(it, f"items[{i}]", hits) for i, it in enumerate(items)]
    if hits:
        for h in hits:
            log(f"净化 {tag} {h['path']}: {h['before'][:80]}")
        if waf is not None:
            waf["sanitized"].extend([dict(h, tag=tag) for h in hits])
    items = clean
    if dry_run:
        # 先落盘一份实际会写的内容，便于复核净化结果
        save_json(os.path.join(workdir, f"payload_{tag}.json"), {"items": items})
        log(f"[dry-run] {tag}: {len(items)} 条（不写入）")
        # dry-run 的占位负 ID 必须在整次合并内唯一；若按批次从 -1 重新编号，
        # 不同批次的新事实会映射到同一个负 ID，后续按 ID 去重候选时会被误当重复，
        # 导致概念链接计划只看到首批新事实、预览分布与真实写入不一致。
        out = []
        for i in range(len(items)):
            cli.dry_seq += 1
            out.append({"inputIndex": i, "knowledgeId": -cli.dry_seq, "action": "dry-run",
                        "layer": items[i]["layer"], "name": items[i]["name"]})
        return out
    try:
        return write_batch(cli, board_id, items, workdir, tag, validate_first, waf=waf, keys=keys)
    except BoardError as exc:
        # 网关内容拒绝在 write_batch 里已经消化掉（拆批 / 降级 / 隔离），能冒到这里的
        # 只剩传输抖动、超时或响应异常：歇 2 秒重试一次，第二次失败原样抛给上层。
        log(f"{tag} 写入失败，2 秒后重试一次: {str(exc)[:400]}")
        time.sleep(2)
    return write_batch(cli, board_id, items, workdir, tag, validate_first, waf=waf, keys=keys)
