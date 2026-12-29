#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Board 知识图谱合并工具（概念 / 事实 / 关系 / 规律）。

子命令：
  export  导出某个 Board 的知识图谱为 JSON
  merge   把来源 Board 的知识图谱合并到目标 Board（默认只做 dry-run 预览，加 --apply 才写入）
  verify  合并后重新导出目标 Board，校验映射、引用完整性与数量

运行时依赖：本机可用的 board CLI（Board 知识图谱 REST 封装）以及 Python 3.9+。
"""

from __future__ import annotations

import argparse
import collections
import copy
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

# 网关（WAF）会把「以 wget / curl + 带扩展名的文件名开头」的字段值判成可疑命令，直接回 405 HTML
# 页而不是 JSON。这类值本身是正常的技术说明（如安装步骤的 excerpt），因此不做内容替换：
# 写入前加一个可读前缀保留原文全文，并在报告里把净化条数报出来。
WAF_CMD_PREFIX_RE = re.compile(r"^\s*(?:sudo\s+)?(?:wget|curl)\s+\S*\.\S*", re.IGNORECASE)
WAF_SAFE_PREFIX = "示例命令："
WAF_GATEWAY_MARKERS = ("HTML 页面而非 JSON", "返回 HTML 页面")
# 单条被拒时的降级阶梯：先丢 excerpt（保留 sourceId），再丢整段 sources，最后隔离。
WAF_DEGRADE_LADDER = ("drop_excerpt", "drop_sources")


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


def chunks(lst: list, n: int = MAX_BATCH):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def rel_key(name: str, src_id, dst_id, rtype) -> tuple:
    return (name or "", str(src_id), str(dst_id), str(rtype))


def rule_key(name: str, concept_ids, pattern) -> tuple:
    return (name or "", tuple(sorted(str(x) for x in (concept_ids or []))), str(pattern or ""))


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------

def run_merge(args) -> int:
    cli = BoardCli(args.board_cmd)
    workdir = os.path.abspath(args.workdir)
    os.makedirs(workdir, exist_ok=True)
    dry_run = not args.apply

    # 1) 来源图谱 & 目标图谱（首次运行沉淀快照，续跑复用 target_before）
    if os.path.isfile(args.source):
        src = load_json(args.source)
    else:
        log(f"导出来源看板 {args.source} ...")
        src = export_board(cli, args.source)
        save_json(os.path.join(workdir, "source.json"), src)
    target_before_path = os.path.join(workdir, "target_before.json")
    if os.path.exists(target_before_path):
        target_before = load_json(target_before_path)
    else:
        log(f"导出目标看板 {args.target_board} ...")
        target_before = export_board(cli, args.target_board)
        if not dry_run:
            save_json(target_before_path, target_before)

    if target_before.get("boardId") not in (None, args.target_board):
        raise SystemExit(
            f"workdir 里的 target_before.json 属于看板 {target_before.get('boardId')}，"
            f"与 --target-board {args.target_board} 不一致；请换一个干净的 workdir")

    state_path = os.path.join(workdir, "state.json")
    if os.path.exists(state_path):
        state = load_json(state_path)
    else:
        state = {}
    if state:
        prev_src, prev_tgt = state.get("source_board"), state.get("target_board")
        if (prev_src not in (None, src.get("boardId"))
                or prev_tgt not in (None, args.target_board)):
            raise SystemExit(
                f"workdir 里的 state.json 属于 {prev_src} → {prev_tgt}，"
                f"与本次 {src.get('boardId')} → {args.target_board} 不一致；请换一个干净的 workdir")
    state.setdefault("source_board", src.get("boardId"))
    state.setdefault("target_board", args.target_board)
    for key in ("fact_map", "fact_reused", "concept_map", "concept_reused",
                "relation_map", "relation_reused", "rule_map", "rule_reused",
                "concept_links", "rule_links", "cross", "cross_reused", "skipped"):
        state.setdefault(key, {} if key != "skipped" else [])
    # 网关保护层的账本：净化（改写了哪些字段）、降级（丢了哪一段）、隔离（哪条没写进去）
    state.setdefault("waf_guard", {"sanitized": [], "degraded": [], "quarantined": []})
    waf = state["waf_guard"]

    def persist():
        if not dry_run:
            save_json(state_path, state)

    S, D = group(src["items"]), group(target_before["items"])
    D_fact_by_name = {f["name"]: f for f in D["fact"]}
    D_concept_by_name = {c["name"]: c for c in D["concept"]}

    # 既有目标关系 / 规律的去重索引
    rel_dedupe: dict[tuple, object] = {}
    for r in D["relation"]:
        md = r.get("metadata") or {}
        rel_dedupe[rel_key(r["name"], md.get("sourceConceptId"), md.get("targetConceptId"), md.get("relationType"))] = r["knowledgeId"]
    rule_dedupe: dict[tuple, object] = {}
    for r in D["rule"]:
        md = r.get("metadata") or {}
        rule_dedupe[rule_key(r["name"], md.get("conceptIds"), md.get("pattern"))] = r["knowledgeId"]

    # 2) facts：同名复用，其余 upsert
    fact_todo: list[tuple[str, dict]] = []
    for f in S["fact"]:
        sid = str(f["knowledgeId"])
        if sid in state["fact_map"]:
            continue
        if f["name"] in D_fact_by_name:
            tid = D_fact_by_name[f["name"]]["knowledgeId"]
            state["fact_map"][sid] = tid
            state["fact_reused"][sid] = tid
        else:
            fact_todo.append((sid, build_fact_item(f)))
    persist()
    log(f"PHASE facts: source={len(S['fact'])} reused={len(state['fact_reused'])} todo={len(fact_todo)}")
    for bi, chunk in enumerate(chunks(fact_todo), 1):
        items = [it for _, it in chunk]
        res = apply_items(cli, args.target_board, items, workdir, f"facts_{bi:02d}",
                          dry_run=dry_run, validate_first=(bi == 1 and args.validate),
                          waf=waf, keys=[sid for sid, _ in chunk])
        for i, (sid, _) in enumerate(chunk):
            kid = res[i].get("knowledgeId")
            if kid is None:
                continue  # 已隔离，等 verify / 报告点出来
            state["fact_map"][sid] = kid
        persist()
        log(f"facts batch {bi}: {len(items)} -> mapped={len(state['fact_map'])}")

    # 2a) 来源资源索引：同一 snippet / 文档来源下的来源事实与概念
    src_facts_by_res: dict[str, list] = {}
    for f in S["fact"]:
        tid = state["fact_map"].get(str(f["knowledgeId"]))
        if tid is None:
            continue
        for rid in resource_ids(f):
            src_facts_by_res.setdefault(rid, [])
            if tid not in src_facts_by_res[rid]:
                src_facts_by_res[rid].append(tid)
    src_concepts_by_res: dict[str, list] = {}
    src_concept_by_id = {str(c["knowledgeId"]): c for c in S["concept"]}
    for c in S["concept"]:
        sid = str(c["knowledgeId"])
        for rid in resource_ids(c):
            src_concepts_by_res.setdefault(rid, [])
            if sid not in src_concepts_by_res[rid]:
                src_concepts_by_res[rid].append(sid)

    # 3) 概念链接计划：own -> relation -> rule -> 来源资源 -> 文本匹配(源事实) -> 文本匹配(目标既有事实) -> 相似度兜底
    src_fact_cands, dst_fact_cands = [], []
    seen_tid = set()

    def add_cand(lst: list, item: dict, tid):
        if tid is None or str(tid) in seen_tid:
            return
        seen_tid.add(str(tid))
        lst.append({"tid": tid, "tokens": tokens(fact_text(item)), "res": resource_ids(item), "name": item.get("name", "")})

    for f in S["fact"]:
        tid = state["fact_map"].get(str(f["knowledgeId"]))
        add_cand(src_fact_cands, f, tid)
    for f in D["fact"]:
        add_cand(dst_fact_cands, f, f["knowledgeId"])
    all_cands = src_fact_cands + dst_fact_cands

    def score_candidates(ctoks: set, cres: set, cands: list, threshold: float, limit: int = 3):
        scored = []
        for c in cands:
            if not ctoks:
                continue
            sc = len(ctoks & c["tokens"]) / len(ctoks)
            if cres and c["res"] and (cres & c["res"]):
                sc += SOURCE_WEIGHT_BONUS
            if sc >= threshold:
                scored.append((sc, c))
        scored.sort(key=lambda x: (-x[0], int(x[1]["tid"])))
        return [(c["tid"], round(sc, 3)) for sc, c in scored[:limit]]

    def best_fallback(ctoks: set, cres: set, cands: list):
        scored = []
        for c in cands:
            sc = (len(ctoks & c["tokens"]) / len(ctoks)) if ctoks else 0.0
            if cres and c["res"] and (c["res"] & cres):
                sc += SOURCE_WEIGHT_BONUS
            scored.append((sc, c))
        if not scored:
            return []
        scored.sort(key=lambda x: (-x[0], int(x[1]["tid"])))
        top = scored[0]
        if top[0] >= SIMILARITY_THRESHOLD:
            return [(c["tid"], round(sc, 3)) for sc, c in scored if sc >= SIMILARITY_THRESHOLD][:3]
        return [(top[1]["tid"], round(top[0], 3))]

    def mapped_of(ids):
        return mapped_facts(ids, state["fact_map"])

    def derive_from_relations(cid):
        out = []
        for r in S["relation"]:
            md = r.get("metadata") or {}
            if str(md.get("sourceConceptId")) == str(cid) or str(md.get("targetConceptId")) == str(cid):
                out.extend(mapped_of(md.get("factIds")))
        return uniq(out)

    def derive_from_rules(cid):
        out = []
        for r in S["rule"]:
            md = r.get("metadata") or {}
            if str(cid) in {str(x) for x in (md.get("conceptIds") or [])}:
                out.extend(mapped_of(md.get("supportFactIds")))
        return uniq(out)

    concept_links = {}
    audit = []
    for c in S["concept"]:
        sid = str(c["knowledgeId"])
        md = c.get("metadata") or {}
        ctoks = tokens(concept_text(c))
        cres = resource_ids(c)
        how = None
        links: list = []
        scored: list = []
        own = mapped_of(md.get("factIds"))
        if own:
            links, how = own, "own"
        if not links:
            rl = derive_from_relations(sid)
            if rl:
                links, how = rl, "relation"
        if not links:
            ru = derive_from_rules(sid)
            if ru:
                links, how = ru, "rule"
        if not links:
            res_links = []
            for rid in sorted(cres):
                res_links.extend(src_facts_by_res.get(rid, []))
            res_links = uniq(res_links)
            if res_links:
                links, how = res_links, "resource"
        if not links:
            scored = score_candidates(ctoks, cres, src_fact_cands, TEXT_LINK_THRESHOLD)
            if scored:
                links, how = [x[0] for x in scored], "text"
        if not links:
            scored = score_candidates(ctoks, cres, dst_fact_cands, TEXT_LINK_THRESHOLD)
            if scored:
                links, how = [x[0] for x in scored], "dst-text"
        if not links:
            scored = best_fallback(ctoks, cres, all_cands)
            if scored:
                links, how = [x[0] for x in scored], "similarity"
        if not links:
            raise BoardError(
                f"概念「{c['name']}」({sid}) 找不到任何可挂接的事实：来源与目标都没有事实。"
                "请先在目标或来源创建至少一条事实，或手工指定链接后再合并。"
            )
        links = uniq(links)[:20]
        concept_links[sid] = {"how": how, "factIds": links}
        state["concept_links"][sid] = concept_links[sid]
        if how in ("text", "dst-text", "similarity"):
            audit.append({"sourceConceptId": c["knowledgeId"], "name": c["name"], "how": how,
                          "matches": [{"factId": tid, "score": sc} for tid, sc in scored]})
    log("concept link how: " + str(dict(collections.Counter(v["how"] for v in concept_links.values()))))

    # 4) concepts：新概念 upsert；同名概念合并 aliases / factIds 到既有概念
    new_concepts: list[tuple[str, dict]] = []
    dup_concepts: list[tuple[str, dict, list]] = []
    for c in S["concept"]:
        sid = str(c["knowledgeId"])
        if sid in state["concept_map"]:
            continue
        md = c.get("metadata") or {}
        links = concept_links[sid]["factIds"]
        if c["name"] in D_concept_by_name:
            tc = D_concept_by_name[c["name"]]
            tid = tc["knowledgeId"]
            tmd = tc.get("metadata") or {}
            merged_aliases = uniq(list(tmd.get("aliases") or []) + list(md.get("aliases") or []))
            merged_facts = uniq(list(tmd.get("factIds") or []) + links)
            cat = tmd.get("category") or md.get("category")
            item_md = {"aliases": merged_aliases, "factIds": merged_facts}
            if cat:
                item_md["category"] = cat
            item = {
                "operation": "upsert", "layer": "concept", "name": tc["name"],
                "description": tc.get("description") or c.get("description") or "",
                "metadata": item_md,
                "confidence": tc.get("confidence", c.get("confidence", 0.7)),
                "sources": [],
            }
            dup_concepts.append((sid, item, tid))
        else:
            item_md = {"aliases": list(md.get("aliases") or []), "factIds": links}
            if md.get("category"):
                item_md["category"] = md["category"]
            item = {
                "operation": "upsert", "layer": "concept", "name": c["name"],
                "description": c.get("description") or "",
                "metadata": item_md,
                "confidence": c.get("confidence", 0.7),
                "sources": [],
            }
            new_concepts.append((sid, item))
    persist()
    log(f"PHASE concepts: total={len(S['concept'])} reused={len(state['concept_reused'])} new_todo={len(new_concepts)} dup_todo={len(dup_concepts)}")
    for bi, chunk in enumerate(chunks(new_concepts), 1):
        res = apply_items(cli, args.target_board, [it for _, it in chunk], workdir, f"concepts_{bi:02d}",
                          dry_run=dry_run, validate_first=(bi == 1 and args.validate),
                          waf=waf, keys=[sid for sid, _ in chunk])
        for i, (sid, _) in enumerate(chunk):
            kid = res[i].get("knowledgeId")
            if kid is None:
                continue
            state["concept_map"][sid] = kid
        persist()
        log(f"concepts batch {bi}: {len(chunk)} -> mapped={len(state['concept_map'])}")
    for sid, item, tid in dup_concepts:
        res = apply_items(cli, args.target_board, [item], workdir, f"concept_dup_{sid}",
                          dry_run=dry_run, waf=waf, keys=[sid])
        got = res[0].get("knowledgeId") if res else tid
        if got is None:
            continue
        if not dry_run and got != tid:
            raise BoardError(f"同名概念「{item['name']}」更新返回了意外的 knowledgeId {got}（期望 {tid}）")
        state["concept_map"][sid] = tid
        state["concept_reused"][sid] = tid
        persist()
        log(f"dup concept merged: {item['name']} -> {tid}")

    # 5) relations：映射两端概念 + 事实引用；端点缺失的关系跳过并记录
    rel_todo: list[tuple[str, dict]] = []
    for r in S["relation"]:
        sid = str(r["knowledgeId"])
        if sid in state["relation_map"]:
            continue
        md = r.get("metadata") or {}
        sm = state["concept_map"].get(str(md.get("sourceConceptId")))
        tm = state["concept_map"].get(str(md.get("targetConceptId")))
        if sm is None or tm is None:
            state["skipped"].append({"layer": "relation", "sourceId": r["knowledgeId"], "name": r["name"],
                                     "reason": "端点概念未映射"})
            log(f"跳过关系「{r['name']}」：端点概念未映射")
            continue
        fids = mapped_of(md.get("factIds"))
        if not fids:
            s_links = list(concept_links.get(str(md.get("sourceConceptId")), {}).get("factIds", []))
            t_links = list(concept_links.get(str(md.get("targetConceptId")), {}).get("factIds", []))
            shared = [x for x in s_links if x in set(t_links)]
            if shared:
                fids = shared
        if not fids:
            res_links = []
            for rid in sorted(resource_ids(r)):
                res_links.extend(src_facts_by_res.get(rid, []))
            fids = uniq(res_links)
        if not fids:
            fids = uniq(s_links + t_links)
        fids = uniq(fids)[:20]
        key = rel_key(r["name"], sm, tm, md.get("relationType"))
        if key in rel_dedupe:
            state["relation_map"][sid] = rel_dedupe[key]
            state["relation_reused"][sid] = rel_dedupe[key]
            continue
        item = {
            "operation": "upsert", "layer": "relation", "name": r["name"],
            "description": r.get("description") or "",
            "metadata": {
                "sourceConceptId": sm, "targetConceptId": tm,
                "relationType": md.get("relationType"), "factIds": fids,
            },
            "confidence": r.get("confidence", 0.7), "sources": [],
        }
        rel_todo.append((sid, item))
        rel_dedupe[key] = "__pending__"
    persist()
    log(f"PHASE relations: source={len(S['relation'])} reused={len(state['relation_reused'])} todo={len(rel_todo)}")
    for bi, chunk in enumerate(chunks(rel_todo), 1):
        res = apply_items(cli, args.target_board, [it for _, it in chunk], workdir, f"relations_{bi:02d}",
                          dry_run=dry_run, validate_first=(bi == 1 and args.validate),
                          waf=waf, keys=[sid for sid, _ in chunk])
        for i, (sid, item) in enumerate(chunk):
            rid = res[i].get("knowledgeId")
            if rid is None:
                continue
            state["relation_map"][sid] = rid
            md = item["metadata"]
            rel_dedupe[rel_key(item["name"], md["sourceConceptId"], md["targetConceptId"], md["relationType"])] = rid
        persist()
        log(f"relations batch {bi}: {len(chunk)}")

    # 6) 跨图主题关联（可选）：基础名（去括号）相同或高置信包含，排除伞概念与自环
    if args.cross_links:
        target_concepts = D["concept"]
        pairs = []
        see = set()
        for sc in S["concept"]:
            sb = strip_parens(sc["name"])
            if not sb:
                continue
            sm = state["concept_map"].get(str(sc["knowledgeId"]))
            if sm is None:
                continue
            for tc in target_concepts:
                tid = tc["knowledgeId"]
                if sm == tid:
                    continue
                tb = strip_parens(tc["name"])
                if not tb:
                    continue
                kind = None
                if sb == tb:
                    kind = "exact"
                elif min(len(sb), len(tb)) >= 4 and min(len(sb), len(tb)) / max(len(sb), len(tb)) >= 0.5 \
                        and (sb in tb or tb in sb):
                    kind = "contain"
                if not kind:
                    continue
                k = (str(sc["knowledgeId"]), str(tid))
                if k in see:
                    continue
                see.add(k)
                pairs.append((sc, tc, kind))
        # 伞概念护栏：同一个目标概念被 >3 个来源概念按包含关系命中，则其包含匹配全部丢弃
        contain_cnt = collections.Counter(str(tc["knowledgeId"]) for _, tc, kind in pairs if kind == "contain")
        cross_todo, cross_meta = [], []
        for sc, tc, kind in pairs:
            if kind == "contain" and contain_cnt[str(tc["knowledgeId"])] > 3:
                continue
            s_src = state["concept_map"].get(str(sc["knowledgeId"]))
            t_tgt = tc["knowledgeId"]
            key = f"{sc['knowledgeId']}->{t_tgt}"
            if key in state["cross"] or key in state["cross_reused"]:
                continue
            name = f"主题关联：{sc['name']} → {tc['name']}"
            rkey = rel_key(name, s_src, t_tgt, "related")
            fids = list(concept_links.get(str(sc["knowledgeId"]), {}).get("factIds", []))
            if not fids:
                log(f"跳过跨图关联「{name}」：无事实引用")
                continue
            if rkey in rel_dedupe:
                state["cross_reused"][key] = rel_dedupe[rkey]
                continue
            item = {
                "operation": "upsert", "layer": "relation", "name": name,
                "description": f"跨图谱主题关联：源概念「{sc['name']}」与目标看板已有概念「{tc['name']}」为同一主题，"
                               f"用于串联两套知识图谱（基础名{'相同' if kind == 'exact' else '包含'}匹配）。",
                "metadata": {"sourceConceptId": s_src, "targetConceptId": t_tgt,
                             "relationType": "related", "factIds": fids},
                "confidence": 0.6, "sources": [],
            }
            cross_todo.append((key, item, sc, tc, kind))
            rel_dedupe[rkey] = "__pending__"
        dropped = sum(1 for _, tc, kind in pairs
                      if kind == "contain" and contain_cnt[str(tc["knowledgeId"])] > 3)
        log(f"PHASE cross-links: {len(cross_todo)} 条（候选 {len(pairs)}，伞概念过滤 {dropped}）")
        for bi, chunk in enumerate(chunks(cross_todo), 1):
            res = apply_items(cli, args.target_board, [it for _, it, _, _, _ in chunk], workdir, f"cross_{bi:02d}",
                              dry_run=dry_run, validate_first=(bi == 1 and args.validate),
                              waf=waf, keys=[key for key, _, _, _, _ in chunk])
            for i, (key, item, sc, tc, kind) in enumerate(chunk):
                rid = res[i].get("knowledgeId")
                if rid is None:
                    continue
                state["cross"][key] = rid
                md = item["metadata"]
                rel_dedupe[rel_key(item["name"], md["sourceConceptId"], md["targetConceptId"], md["relationType"])] = rid
            persist()
            log(f"cross-links batch {bi}: {len(chunk)}")

    # 7) rules：映射 conceptIds / supportFactIds
    #    原生 metadata 优先；缺失时按来源资源（同一 snippet / 文档）补，
    #    规律的概念再退到来源文档所在目录名与概念来源文档标题相同的文档级概念。
    resource_meta: dict | None = None

    def get_resource_meta() -> dict:
        nonlocal resource_meta
        if resource_meta is None:
            board_id = src.get("boardId")
            if not board_id:
                resource_meta = {}
            else:
                try:
                    resource_meta = fetch_board_resources(cli, board_id)
                except BoardError as exc:
                    log(f"读取来源看板资源目录失败，跳过目录级规律链接: {exc}")
                    resource_meta = {}
        return resource_meta

    def rule_resource_facts(r) -> list:
        out = []
        for rid in sorted(resource_ids(r)):
            out.extend(src_facts_by_res.get(rid, []))
        return uniq(out)

    def same_resource_concepts(r) -> list:
        out = []
        for rid in sorted(resource_ids(r)):
            out.extend(src_concepts_by_res.get(rid, []))
        return uniq(out)

    def doc_folder_concepts(r) -> list:
        """规律来源资源所在目录（父目录）里，与目录同名的文档资源挂的概念。"""
        meta = get_resource_meta()
        if not meta:
            return []
        rule_res = [meta[rid] for rid in resource_ids(r) if rid in meta]
        if not rule_res:
            return []
        parent_ids = {str(x.get("parentId")) for x in rule_res if x.get("parentId") is not None}
        folder_names = set()
        for x in rule_res:
            parts = [p for p in (x.get("path") or "").split("/") if p]
            folder_names.update(parts[:-1])
        if not folder_names:
            return []
        hits = []
        for sid, c in src_concept_by_id.items():
            if sid not in state["concept_map"]:
                continue
            for rid in resource_ids(c):
                rm = meta.get(rid)
                if not rm:
                    continue
                title = rm.get("title") or ""
                if not title:
                    parts = [p for p in (rm.get("path") or "").split("/") if p]
                    title = parts[-1] if parts else ""
                if title and title in folder_names and str(rm.get("parentId")) in parent_ids:
                    hits.append(sid)
                    break
        return uniq(hits)

    def mapped_concepts(sids) -> list:
        return uniq([state["concept_map"].get(str(x)) for x in sids
                     if state["concept_map"].get(str(x)) is not None])

    rule_todo: list[tuple[str, dict]] = []
    for r in S["rule"]:
        sid = str(r["knowledgeId"])
        if sid in state["rule_map"]:
            continue
        md = r.get("metadata") or {}
        src_cids = [str(x) for x in (md.get("conceptIds") or [])]
        chosen_src_cids = [x for x in src_cids if state["concept_map"].get(x) is not None]
        cids = mapped_concepts(chosen_src_cids)
        concept_how = "native" if cids else None
        if not cids:
            chosen_src_cids = same_resource_concepts(r)
            cids = mapped_concepts(chosen_src_cids)
            if cids:
                concept_how = "resource"
        if not cids:
            chosen_src_cids = doc_folder_concepts(r)
            cids = mapped_concepts(chosen_src_cids)
            if cids:
                concept_how = "folder"
        fids = mapped_of(md.get("supportFactIds"))
        fact_how = "native" if fids else None
        if not fids:
            fids = rule_resource_facts(r)
            if fids:
                fact_how = "resource"
        if not fids:
            cand = []
            for x in chosen_src_cids:
                cand.extend(concept_links.get(str(x), {}).get("factIds", []))
            fids = uniq(cand)
            if fids:
                fact_how = "concept"
        fids = uniq(fids)[:20]
        state["rule_links"][sid] = {"how": concept_how, "conceptIds": cids,
                                    "supportFactIds": fids, "factHow": fact_how}
        if not cids:
            log(f"规律「{r['name']}」({sid}) 没有可确定的概念链接：源 metadata.conceptIds 为空，同资源/目录也没有概念")
        if not fids:
            log(f"规律「{r['name']}」({sid}) 没有可确定的事实链接：源 metadata.supportFactIds 为空，同资源事实与概念链接也为空")
        key = rule_key(r["name"], cids, md.get("pattern"))
        if key in rule_dedupe:
            state["rule_map"][sid] = rule_dedupe[key]
            state["rule_reused"][sid] = rule_dedupe[key]
            continue
        item = {
            "operation": "upsert", "layer": "rule", "name": r["name"],
            "description": r.get("description") or "",
            "metadata": {
                "conceptIds": cids, "pattern": md.get("pattern"),
                "patternType": md.get("patternType"), "supportFactIds": fids,
            },
            "confidence": r.get("confidence", 0.7), "sources": [],
        }
        rule_todo.append((sid, item))
        rule_dedupe[key] = "__pending__"
    persist()
    log(f"PHASE rules: source={len(S['rule'])} reused={len(state['rule_reused'])} todo={len(rule_todo)}")
    for bi, chunk in enumerate(chunks(rule_todo), 1):
        res = apply_items(cli, args.target_board, [it for _, it in chunk], workdir, f"rules_{bi:02d}",
                          dry_run=dry_run, validate_first=(bi == 1 and args.validate),
                          waf=waf, keys=[sid for sid, _ in chunk])
        for i, (sid, item) in enumerate(chunk):
            rid = res[i].get("knowledgeId")
            if rid is None:
                continue
            state["rule_map"][sid] = rid
            md = item["metadata"]
            rule_dedupe[rule_key(item["name"], md["conceptIds"], md["pattern"])] = rid
        persist()
        log(f"rules batch {bi}: {len(chunk)}")

    # 8) 汇总
    def created(m, reused):
        return len(m) - len(reused)

    how_counts = dict(collections.Counter(v["how"] for v in state["concept_links"].values()))
    rule_how_counts = dict(collections.Counter(v.get("how") for v in state.get("rule_links", {}).values()))
    rule_fact_how_counts = dict(collections.Counter(v.get("factHow") for v in state.get("rule_links", {}).values()))
    summary = {
        "dryRun": dry_run,
        "sourceBoard": src.get("boardId"),
        "targetBoard": args.target_board,
        "sourceCounts": {k: len(v) for k, v in S.items()},
        "beforeCounts": {k: len(v) for k, v in D.items()},
        "created": {
            "fact": created(state["fact_map"], state["fact_reused"]),
            "concept": created(state["concept_map"], state["concept_reused"]),
            "relation": created(state["relation_map"], state["relation_reused"]) + len(state["cross"]),
            "rule": created(state["rule_map"], state["rule_reused"]),
        },
        "reusedExisting": {
            "fact": len(state["fact_reused"]), "concept": len(state["concept_reused"]),
            "relation": len(state["relation_reused"]), "rule": len(state["rule_reused"]),
        },
        "crossLinks": len(state["cross"]),
        "skipped": state["skipped"],
        "conceptLinkHow": how_counts,
        "ruleLinkHow": rule_how_counts,
        "ruleFactHow": rule_fact_how_counts,
        "wafGuard": {
            "sanitized": len(waf["sanitized"]),
            "degraded": len(waf["degraded"]),
            "quarantined": len(waf["quarantined"]),
            "sanitizedFields": waf["sanitized"],
            "degradedItems": waf["degraded"],
            "quarantine": waf["quarantined"],
        },
    }
    state["summary"] = summary
    persist()
    report = {"summary": summary, "heuristicLinks": audit}
    save_json(os.path.join(workdir, "plan.json" if dry_run else "apply_report.json"), report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if dry_run:
        log("dry-run 完成，未写入目标看板；加 --apply 才会真正写入。")
    else:
        log(f"merge 完成；使用 verify 子命令做合并后校验。workdir={workdir}")
    return 0


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def run_verify(args) -> int:
    cli = BoardCli(args.board_cmd)
    workdir = os.path.abspath(args.workdir)
    state_path = os.path.join(workdir, "state.json")
    if not os.path.exists(state_path):
        raise BoardError(f"找不到 {state_path}：请先用 --apply 跑 merge")
    state = load_json(state_path)
    src_path = args.source or os.path.join(workdir, "source.json")
    if os.path.isfile(src_path):
        src = load_json(src_path)
    else:
        src = export_board(cli, state.get("source_board") or args.source)
        save_json(os.path.join(workdir, "source.json"), src)
    target_before_path = os.path.join(workdir, "target_before.json")
    if not os.path.exists(target_before_path):
        raise BoardError(f"找不到 {target_before_path}")
    target_before = load_json(target_before_path)
    log(f"导出目标看板 {args.target_board} 做校验 ...")
    target_after = export_board(cli, args.target_board)
    save_json(os.path.join(workdir, "target_after.json"), target_after)

    S, B, A = group(src["items"]), group(target_before["items"]), group(target_after["items"])
    A_by_id = {layer: {str(it["knowledgeId"]): it for it in A[layer]} for layer in LAYERS}
    errors: list[str] = []
    # 被网关隔离的条目本来就没有映射，单独算一类（不是静默丢数据，报告里点名）
    waf = state.get("waf_guard") or {}
    quarantined = {(str(e.get("layer")), str(e.get("sourceId")))
                   for e in (waf.get("quarantined") or [])}

    def is_quarantined(layer: str, source_id) -> bool:
        return (layer, str(source_id)) in quarantined

    def check_ref(layer: str, kid, ref_layer: str, label: str):
        if str(kid) not in A_by_id[ref_layer]:
            errors.append(f"{layer} {label} 引用了不存在的 {ref_layer} {kid}")
            return False
        return True

    # source facts -> target facts
    for f in S["fact"]:
        sid = str(f["knowledgeId"])
        tid = state["fact_map"].get(sid)
        if tid is None:
            if is_quarantined("fact", sid):
                continue
            errors.append(f"事实「{f['name']}」({sid}) 未映射")
            continue
        if str(tid) not in A_by_id["fact"]:
            errors.append(f"事实「{f['name']}」映射到不存在的 {tid}")

    # concepts
    for c in S["concept"]:
        sid = str(c["knowledgeId"])
        tid = state["concept_map"].get(sid)
        if tid is None:
            if is_quarantined("concept", sid):
                continue
            errors.append(f"概念「{c['name']}」({sid}) 未映射")
            continue
        tc = A_by_id["concept"].get(str(tid))
        if not tc:
            errors.append(f"概念「{c['name']}」映射到不存在的 {tid}")
            continue
        fids = (tc.get("metadata") or {}).get("factIds") or []
        if not fids:
            errors.append(f"概念「{c['name']}」({tid}) 缺少 factIds")
        for fid in fids:
            check_ref("concept", fid, "fact", f"「{c['name']}」({tid})")
        planned = state["concept_links"].get(sid, {}).get("factIds", [])
        if not planned:
            errors.append(f"概念「{c['name']}」({sid}) 没有链接计划记录")
        for fid in planned:
            if fid not in fids:
                errors.append(f"概念「{c['name']}」({tid}) 缺少计划链接事实 {fid}")

    # relations
    for r in S["relation"]:
        sid = str(r["knowledgeId"])
        rid = state["relation_map"].get(sid)
        if rid is None:
            if is_quarantined("relation", sid):
                continue
            errors.append(f"关系「{r['name']}」({sid}) 未映射")
            continue
        tr = A_by_id["relation"].get(str(rid))
        if not tr:
            errors.append(f"关系「{r['name']}」映射到不存在的 {rid}")
            continue
        md = tr.get("metadata") or {}
        check_ref("relation", md.get("sourceConceptId"), "concept", f"「{r['name']}」({rid}) 源端")
        check_ref("relation", md.get("targetConceptId"), "concept", f"「{r['name']}」({rid}) 目标端")
        rfids = md.get("factIds") or []
        if not rfids:
            errors.append(f"关系「{r['name']}」({rid}) 缺少 factIds")
        for fid in rfids:
            check_ref("relation", fid, "fact", f"「{r['name']}」({rid})")

    # rules
    for r in S["rule"]:
        sid = str(r["knowledgeId"])
        rid = state["rule_map"].get(sid)
        if rid is None:
            if is_quarantined("rule", sid):
                continue
            errors.append(f"规律「{r['name']}」({sid}) 未映射")
            continue
        tr = A_by_id["rule"].get(str(rid))
        if not tr:
            errors.append(f"规律「{r['name']}」映射到不存在的 {rid}")
            continue
        md = tr.get("metadata") or {}
        cids = md.get("conceptIds") or []
        if not cids:
            errors.append(f"规律「{r['name']}」({rid}) 缺少 conceptIds")
        for cid in cids:
            check_ref("rule", cid, "concept", f"「{r['name']}」({rid})")
        fids = md.get("supportFactIds") or []
        if not fids:
            errors.append(f"规律「{r['name']}」({rid}) 缺少 supportFactIds")
        for fid in fids:
            check_ref("rule", fid, "fact", f"「{r['name']}」({rid})")
        planned = state.get("rule_links", {}).get(sid)
        if planned is None:
            errors.append(f"规律「{r['name']}」({sid}) 没有链接计划记录")
        elif sid not in state.get("rule_reused", {}):
            for cid in planned.get("conceptIds") or []:
                if cid not in cids:
                    errors.append(f"规律「{r['name']}」({rid}) 缺少计划链接概念 {cid}")
            for fid in planned.get("supportFactIds") or []:
                if fid not in fids:
                    errors.append(f"规律「{r['name']}」({rid}) 缺少计划链接事实 {fid}")

    # cross links
    for key, rid in list(state["cross"].items()) + list(state["cross_reused"].items()):
        tr = A_by_id["relation"].get(str(rid))
        if not tr:
            errors.append(f"跨图关联 {key} 指向不存在的关系 {rid}")
            continue
        md = tr.get("metadata") or {}
        check_ref("cross", md.get("sourceConceptId"), "concept", f"{key} 源端")
        check_ref("cross", md.get("targetConceptId"), "concept", f"{key} 目标端")
        cfids = md.get("factIds") or []
        if not cfids:
            errors.append(f"跨图关联 {key} 缺少 factIds")
        for fid in cfids:
            check_ref("cross", fid, "fact", key)

    # counts
    expected = {
        "fact": len(B["fact"]) + (len(state["fact_map"]) - len(state["fact_reused"])),
        "concept": len(B["concept"]) + (len(state["concept_map"]) - len(state["concept_reused"])),
        "relation": len(B["relation"]) + (len(state["relation_map"]) - len(state["relation_reused"])) + len(state["cross"]),
        "rule": len(B["rule"]) + (len(state["rule_map"]) - len(state["rule_reused"])),
    }
    actual = {k: len(A[k]) for k in LAYERS}
    for layer in LAYERS:
        if actual[layer] != expected[layer]:
            errors.append(f"{layer} 数量不符：期望 {expected[layer]}，实际 {actual[layer]}")

    report = {
        "beforeCounts": {k: len(B[k]) for k in LAYERS},
        "afterCounts": actual,
        "expectedCounts": expected,
        "conceptLinkHow": dict(collections.Counter(v.get("how") for v in state["concept_links"].values())),
        "ruleLinkHow": dict(collections.Counter(v.get("how") for v in state.get("rule_links", {}).values())),
        "ruleFactHow": dict(collections.Counter(v.get("factHow") for v in state.get("rule_links", {}).values())),
        "skipped": state.get("skipped"),
        "wafGuard": {
            "sanitized": len(waf.get("sanitized") or []),
            "degraded": len(waf.get("degraded") or []),
            "quarantined": len(quarantined),
            "quarantine": waf.get("quarantined"),
        },
        "errors": errors,
    }
    save_json(os.path.join(workdir, "verify_report.json"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if errors:
        log(f"VERIFY FAILED: {len(errors)} 个问题")
        return 1
    log("VERIFY PASSED: 映射、引用与数量全部通过")
    return 0


# ---------------------------------------------------------------------------
# cli
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Board 知识图谱导出 / 合并 / 校验工具")
    parser.add_argument("--board-cmd", default=os.environ.get("BOARD_CMD", "board"),
                        help="board CLI 可执行文件名或完整路径（默认取 BOARD_CMD 或 board）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="导出知识图谱为 JSON")
    p_exp.add_argument("--board", required=True)
    p_exp.add_argument("--out", required=True)

    p_merge = sub.add_parser("merge", help="合并来源知识图谱到目标看板（默认 dry-run）")
    p_merge.add_argument("--source", required=True, help="来源 boardId 或已导出的 JSON 文件路径")
    p_merge.add_argument("--target-board", required=True)
    p_merge.add_argument("--workdir", default="board-merge-work", help="状态 / 快照 / payload 目录")
    p_merge.add_argument("--apply", action="store_true", help="真正写入目标看板（不加只做 dry-run）")
    p_merge.add_argument("--no-cross-links", dest="cross_links", action="store_false",
                         help="禁用跨图主题关联（related 关系）")
    p_merge.set_defaults(cross_links=True)
    p_merge.add_argument("--no-validate", dest="validate", action="store_false",
                         help="跳过首个批次写入前的 validate-only 预检")
    p_merge.set_defaults(validate=True)

    p_ver = sub.add_parser("verify", help="合并后校验")
    p_ver.add_argument("--target-board", required=True)
    p_ver.add_argument("--workdir", default="board-merge-work")
    p_ver.add_argument("--source", default=None, help="默认读 workdir/source.json")

    args = parser.parse_args()
    try:
        if args.cmd == "export":
            cli = BoardCli(args.board_cmd)
            data = export_board(cli, args.board)
            save_json(os.path.abspath(args.out), data)
            counts = dict(collections.Counter(it.get("layer") for it in data["items"]))
            log(f"导出完成: {args.out} total={len(data['items'])} layers={counts}")
            return 0
        if args.cmd == "merge":
            return run_merge(args)
        if args.cmd == "verify":
            return run_verify(args)
    except BoardError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
