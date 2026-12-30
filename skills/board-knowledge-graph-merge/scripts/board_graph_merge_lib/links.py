#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""概念链接计划：own / relation / rule / 资源 / 文本 / 相似度。"""

from __future__ import annotations

import collections

from .common import (BoardError, SIMILARITY_THRESHOLD, SOURCE_WEIGHT_BONUS,
                     TEXT_LINK_THRESHOLD, concept_text, fact_text, log,
                     resource_ids, tokens, uniq)


def plan_concept_links(ctx):
    # 3) 概念链接计划：own -> relation -> rule -> 来源资源 -> 文本匹配(源事实) -> 文本匹配(目标既有事实) -> 相似度兜底
    src_fact_cands, dst_fact_cands = [], []
    seen_tid = set()

    def add_cand(lst: list, item: dict, tid):
        if tid is None or str(tid) in seen_tid:
            return
        seen_tid.add(str(tid))
        lst.append({"tid": tid, "tokens": tokens(fact_text(item)), "res": resource_ids(item), "name": item.get("name", "")})

    for f in ctx.S["fact"]:
        tid = ctx.state["fact_map"].get(str(f["knowledgeId"]))
        add_cand(src_fact_cands, f, tid)
    for f in ctx.D["fact"]:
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

    def derive_from_relations(cid):
        out = []
        for r in ctx.S["relation"]:
            md = r.get("metadata") or {}
            if str(md.get("sourceConceptId")) == str(cid) or str(md.get("targetConceptId")) == str(cid):
                out.extend(ctx.mapped_of(md.get("factIds")))
        return uniq(out)

    def derive_from_rules(cid):
        out = []
        for r in ctx.S["rule"]:
            md = r.get("metadata") or {}
            if str(cid) in {str(x) for x in (md.get("conceptIds") or [])}:
                out.extend(ctx.mapped_of(md.get("supportFactIds")))
        return uniq(out)

    ctx.concept_links = {}
    ctx.audit = []
    for c in ctx.S["concept"]:
        sid = str(c["knowledgeId"])
        md = c.get("metadata") or {}
        ctoks = tokens(concept_text(c))
        cres = resource_ids(c)
        how = None
        links: list = []
        scored: list = []
        own = ctx.mapped_of(md.get("factIds"))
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
                res_links.extend(ctx.src_facts_by_res.get(rid, []))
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
        ctx.concept_links[sid] = {"how": how, "factIds": links}
        ctx.state["concept_links"][sid] = ctx.concept_links[sid]
        if how in ("text", "dst-text", "similarity"):
            ctx.audit.append({"sourceConceptId": c["knowledgeId"], "name": c["name"], "how": how,
                          "matches": [{"factId": tid, "score": sc} for tid, sc in scored]})
    log("concept link how: " + str(dict(collections.Counter(v["how"] for v in ctx.concept_links.values()))))
