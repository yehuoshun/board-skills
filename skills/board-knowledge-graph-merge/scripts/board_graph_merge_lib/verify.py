#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并后校验：映射、引用完整性与数量。"""

from __future__ import annotations

import collections
import json
import os

from .common import (BoardCli, BoardError, LAYERS, export_board, group,
                     load_json, log, save_json)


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
    warnings: list[str] = []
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
        planned_cids = (state.get("rule_links", {}).get(sid) or {}).get("conceptIds") or []
        if not cids and planned_cids:
            errors.append(f"规律「{r['name']}」({rid}) 缺少 conceptIds")
        elif not cids:
            warnings.append(f"规律「{r['name']}」({rid}) 源图无概念链接，按要求保留空 conceptIds")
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
        "warnings": warnings,
    }
    save_json(os.path.join(workdir, "verify_report.json"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if errors:
        log(f"VERIFY FAILED: {len(errors)} 个问题")
        return 1
    log("VERIFY PASSED: 映射、引用与数量全部通过")
    return 0
