#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""concepts 与 relations 合并。"""

from __future__ import annotations

from .common import chunks, log, rel_key, resource_ids, uniq
from .waf_guard import BoardError, apply_items


def run_concepts(ctx):
    # 4) concepts：新概念 upsert；同名概念合并 aliases / factIds 到既有概念
    new_concepts: list[tuple[str, dict]] = []
    dup_concepts: list[tuple[str, dict, list]] = []
    for c in ctx.S["concept"]:
        sid = str(c["knowledgeId"])
        if sid in ctx.state["concept_map"]:
            continue
        md = c.get("metadata") or {}
        links = ctx.concept_links[sid]["factIds"]
        if c["name"] in ctx.D_concept_by_name:
            tc = ctx.D_concept_by_name[c["name"]]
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
    ctx.persist()
    log(f"PHASE concepts: total={len(ctx.S['concept'])} reused={len(ctx.state['concept_reused'])} new_todo={len(new_concepts)} dup_todo={len(dup_concepts)}")
    for bi, chunk in enumerate(chunks(new_concepts), 1):
        res = apply_items(ctx.cli, ctx.args.target_board, [it for _, it in chunk], ctx.workdir, f"concepts_{bi:02d}",
                          dry_run=ctx.dry_run, validate_first=(bi == 1 and ctx.args.validate),
                          waf=ctx.waf, keys=[sid for sid, _ in chunk])
        for i, (sid, _) in enumerate(chunk):
            kid = res[i].get("knowledgeId")
            if kid is None:
                continue
            ctx.state["concept_map"][sid] = kid
        ctx.persist()
        log(f"concepts batch {bi}: {len(chunk)} -> mapped={len(ctx.state['concept_map'])}")
    for sid, item, tid in dup_concepts:
        res = apply_items(ctx.cli, ctx.args.target_board, [item], ctx.workdir, f"concept_dup_{sid}",
                          dry_run=ctx.dry_run, waf=ctx.waf, keys=[sid])
        got = res[0].get("knowledgeId") if res else tid
        if got is None:
            continue
        if not ctx.dry_run and got != tid:
            raise BoardError(f"同名概念「{item['name']}」更新返回了意外的 knowledgeId {got}（期望 {tid}）")
        ctx.state["concept_map"][sid] = tid
        ctx.state["concept_reused"][sid] = tid
        ctx.persist()
        log(f"dup concept merged: {item['name']} -> {tid}")


def run_relations(ctx):
    # 5) relations：映射两端概念 + 事实引用；端点缺失的关系跳过并记录
    rel_todo: list[tuple[str, dict]] = []
    for r in ctx.S["relation"]:
        sid = str(r["knowledgeId"])
        if sid in ctx.state["relation_map"]:
            continue
        md = r.get("metadata") or {}
        sm = ctx.state["concept_map"].get(str(md.get("sourceConceptId")))
        tm = ctx.state["concept_map"].get(str(md.get("targetConceptId")))
        if sm is None or tm is None:
            ctx.state["skipped"].append({"layer": "relation", "sourceId": r["knowledgeId"], "name": r["name"],
                                     "reason": "端点概念未映射"})
            log(f"跳过关系「{r['name']}」：端点概念未映射")
            continue
        fids = ctx.mapped_of(md.get("factIds"))
        if not fids:
            s_links = list(ctx.concept_links.get(str(md.get("sourceConceptId")), {}).get("factIds", []))
            t_links = list(ctx.concept_links.get(str(md.get("targetConceptId")), {}).get("factIds", []))
            shared = [x for x in s_links if x in set(t_links)]
            if shared:
                fids = shared
        if not fids:
            res_links = []
            for rid in sorted(resource_ids(r)):
                res_links.extend(ctx.src_facts_by_res.get(rid, []))
            fids = uniq(res_links)
        if not fids:
            fids = uniq(s_links + t_links)
        fids = uniq(fids)[:20]
        key = rel_key(r["name"], sm, tm, md.get("relationType"))
        if key in ctx.rel_dedupe:
            ctx.state["relation_map"][sid] = ctx.rel_dedupe[key]
            ctx.state["relation_reused"][sid] = ctx.rel_dedupe[key]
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
        ctx.rel_dedupe[key] = "__pending__"
    ctx.persist()
    log(f"PHASE relations: source={len(ctx.S['relation'])} reused={len(ctx.state['relation_reused'])} todo={len(rel_todo)}")
    for bi, chunk in enumerate(chunks(rel_todo), 1):
        res = apply_items(ctx.cli, ctx.args.target_board, [it for _, it in chunk], ctx.workdir, f"relations_{bi:02d}",
                          dry_run=ctx.dry_run, validate_first=(bi == 1 and ctx.args.validate),
                          waf=ctx.waf, keys=[sid for sid, _ in chunk])
        for i, (sid, item) in enumerate(chunk):
            rid = res[i].get("knowledgeId")
            if rid is None:
                continue
            ctx.state["relation_map"][sid] = rid
            md = item["metadata"]
            ctx.rel_dedupe[rel_key(item["name"], md["sourceConceptId"], md["targetConceptId"], md["relationType"])] = rid
        ctx.persist()
        log(f"relations batch {bi}: {len(chunk)}")
