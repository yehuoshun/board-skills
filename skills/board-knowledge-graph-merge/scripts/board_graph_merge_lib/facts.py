#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""facts 合并与来源资源索引。"""

from __future__ import annotations

from .common import build_fact_item, chunks, log, resource_ids
from .waf_guard import apply_items


def run_facts(ctx):
    # 2) facts：同名复用，其余 upsert
    fact_todo: list[tuple[str, dict]] = []
    for f in ctx.S["fact"]:
        sid = str(f["knowledgeId"])
        if sid in ctx.state["fact_map"]:
            continue
        if f["name"] in ctx.D_fact_by_name:
            tid = ctx.D_fact_by_name[f["name"]]["knowledgeId"]
            ctx.state["fact_map"][sid] = tid
            ctx.state["fact_reused"][sid] = tid
        else:
            fact_todo.append((sid, build_fact_item(f)))
    ctx.persist()
    log(f"PHASE facts: source={len(ctx.S['fact'])} reused={len(ctx.state['fact_reused'])} todo={len(fact_todo)}")
    for bi, chunk in enumerate(chunks(fact_todo), 1):
        items = [it for _, it in chunk]
        res = apply_items(ctx.cli, ctx.args.target_board, items, ctx.workdir, f"facts_{bi:02d}",
                          dry_run=ctx.dry_run, validate_first=(bi == 1 and ctx.args.validate),
                          waf=ctx.waf, keys=[sid for sid, _ in chunk])
        for i, (sid, _) in enumerate(chunk):
            kid = res[i].get("knowledgeId")
            if kid is None:
                continue  # 已隔离，等 verify / 报告点出来
            ctx.state["fact_map"][sid] = kid
        ctx.persist()
        log(f"facts batch {bi}: {len(items)} -> mapped={len(ctx.state['fact_map'])}")


def build_resource_indexes(ctx):
    # 2a) 来源资源索引：同一 snippet / 文档来源下的来源事实与概念
    ctx.src_facts_by_res: dict[str, list] = {}
    for f in ctx.S["fact"]:
        tid = ctx.state["fact_map"].get(str(f["knowledgeId"]))
        if tid is None:
            continue
        for rid in resource_ids(f):
            ctx.src_facts_by_res.setdefault(rid, [])
            if tid not in ctx.src_facts_by_res[rid]:
                ctx.src_facts_by_res[rid].append(tid)
    ctx.src_concepts_by_res: dict[str, list] = {}
    ctx.src_concept_by_id = {str(c["knowledgeId"]): c for c in ctx.S["concept"]}
    for c in ctx.S["concept"]:
        sid = str(c["knowledgeId"])
        for rid in resource_ids(c):
            ctx.src_concepts_by_res.setdefault(rid, [])
            if sid not in ctx.src_concepts_by_res[rid]:
                ctx.src_concepts_by_res[rid].append(sid)
