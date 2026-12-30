#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨图主题关联（exact / contain + 伞概念护栏）。"""

from __future__ import annotations

import collections

from .common import chunks, log, rel_key, strip_parens
from .waf_guard import apply_items


def run_cross_links(ctx):
    # 6) 跨图主题关联（可选）：基础名（去括号）相同或高置信包含，排除伞概念与自环
    if ctx.args.cross_links:
        target_concepts = ctx.D["concept"]
        pairs = []
        see = set()
        for sc in ctx.S["concept"]:
            sb = strip_parens(sc["name"])
            if not sb:
                continue
            sm = ctx.state["concept_map"].get(str(sc["knowledgeId"]))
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
            s_src = ctx.state["concept_map"].get(str(sc["knowledgeId"]))
            t_tgt = tc["knowledgeId"]
            key = f"{sc['knowledgeId']}->{t_tgt}"
            if key in ctx.state["cross"] or key in ctx.state["cross_reused"]:
                continue
            name = f"主题关联：{sc['name']} → {tc['name']}"
            rkey = rel_key(name, s_src, t_tgt, "related")
            fids = list(ctx.concept_links.get(str(sc["knowledgeId"]), {}).get("factIds", []))
            if not fids:
                log(f"跳过跨图关联「{name}」：无事实引用")
                continue
            if rkey in ctx.rel_dedupe:
                ctx.state["cross_reused"][key] = ctx.rel_dedupe[rkey]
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
            ctx.rel_dedupe[rkey] = "__pending__"
        dropped = sum(1 for _, tc, kind in pairs
                      if kind == "contain" and contain_cnt[str(tc["knowledgeId"])] > 3)
        log(f"PHASE cross-links: {len(cross_todo)} 条（候选 {len(pairs)}，伞概念过滤 {dropped}）")
        for bi, chunk in enumerate(chunks(cross_todo), 1):
            res = apply_items(ctx.cli, ctx.args.target_board, [it for _, it, _, _, _ in chunk], ctx.workdir, f"cross_{bi:02d}",
                              dry_run=ctx.dry_run, validate_first=(bi == 1 and ctx.args.validate),
                              waf=ctx.waf, keys=[key for key, _, _, _, _ in chunk])
            for i, (key, item, sc, tc, kind) in enumerate(chunk):
                rid = res[i].get("knowledgeId")
                if rid is None:
                    continue
                ctx.state["cross"][key] = rid
                md = item["metadata"]
                ctx.rel_dedupe[rel_key(item["name"], md["sourceConceptId"], md["targetConceptId"], md["relationType"])] = rid
            ctx.persist()
            log(f"cross-links batch {bi}: {len(chunk)}")
