#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rules 合并与链接补齐（原生 / 同资源 / 目录级）。"""

from __future__ import annotations

from .common import chunks, fetch_board_resources, log, resource_ids, rule_key, uniq
from .waf_guard import BoardError, apply_items


def run_rules(ctx):
    # 7) rules：映射 conceptIds / supportFactIds
    #    原生 metadata 优先；缺失时按来源资源（同一 snippet / 文档）补，
    #    规律的概念再退到来源文档所在目录名与概念来源文档标题相同的文档级概念。
    resource_meta: dict | None = None

    def get_resource_meta() -> dict:
        nonlocal resource_meta
        if resource_meta is None:
            board_id = ctx.src.get("boardId")
            if not board_id:
                resource_meta = {}
            else:
                try:
                    resource_meta = fetch_board_resources(ctx.cli, board_id)
                except BoardError as exc:
                    log(f"读取来源看板资源目录失败，跳过目录级规律链接: {exc}")
                    resource_meta = {}
        return resource_meta

    def rule_resource_facts(r) -> list:
        out = []
        for rid in sorted(resource_ids(r)):
            out.extend(ctx.src_facts_by_res.get(rid, []))
        return uniq(out)

    def same_resource_concepts(r) -> list:
        out = []
        for rid in sorted(resource_ids(r)):
            out.extend(ctx.src_concepts_by_res.get(rid, []))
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
        for sid, c in ctx.src_concept_by_id.items():
            if sid not in ctx.state["concept_map"]:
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
        return uniq([ctx.state["concept_map"].get(str(x)) for x in sids
                     if ctx.state["concept_map"].get(str(x)) is not None])

    rule_todo: list[tuple[str, dict]] = []
    for r in ctx.S["rule"]:
        sid = str(r["knowledgeId"])
        if sid in ctx.state["rule_map"]:
            continue
        md = r.get("metadata") or {}
        src_cids = [str(x) for x in (md.get("conceptIds") or [])]
        chosen_src_cids = [x for x in src_cids if ctx.state["concept_map"].get(x) is not None]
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
        fids = ctx.mapped_of(md.get("supportFactIds"))
        fact_how = "native" if fids else None
        if not fids:
            fids = rule_resource_facts(r)
            if fids:
                fact_how = "resource"
        if not fids:
            cand = []
            for x in chosen_src_cids:
                cand.extend(ctx.concept_links.get(str(x), {}).get("factIds", []))
            fids = uniq(cand)
            if fids:
                fact_how = "concept"
        fids = uniq(fids)[:20]
        ctx.state["rule_links"][sid] = {"how": concept_how, "conceptIds": cids,
                                    "supportFactIds": fids, "factHow": fact_how}
        if not cids:
            log(f"规律「{r['name']}」({sid}) 没有可确定的概念链接：源 metadata.conceptIds 为空，同资源/目录也没有概念")
        if not fids:
            log(f"规律「{r['name']}」({sid}) 没有可确定的事实链接：源 metadata.supportFactIds 为空，同资源事实与概念链接也为空")
        key = rule_key(r["name"], cids, md.get("pattern"))
        if key in ctx.rule_dedupe:
            ctx.state["rule_map"][sid] = ctx.rule_dedupe[key]
            ctx.state["rule_reused"][sid] = ctx.rule_dedupe[key]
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
        ctx.rule_dedupe[key] = "__pending__"
    ctx.persist()
    log(f"PHASE rules: source={len(ctx.S['rule'])} reused={len(ctx.state['rule_reused'])} todo={len(rule_todo)}")
    for bi, chunk in enumerate(chunks(rule_todo), 1):
        res = apply_items(ctx.cli, ctx.args.target_board, [it for _, it in chunk], ctx.workdir, f"rules_{bi:02d}",
                          dry_run=ctx.dry_run, validate_first=(bi == 1 and ctx.args.validate),
                          waf=ctx.waf, keys=[sid for sid, _ in chunk])
        for i, (sid, item) in enumerate(chunk):
            rid = res[i].get("knowledgeId")
            if rid is None:
                continue
            ctx.state["rule_map"][sid] = rid
            md = item["metadata"]
            ctx.rule_dedupe[rule_key(item["name"], md["conceptIds"], md["pattern"])] = rid
        ctx.persist()
        log(f"rules batch {bi}: {len(chunk)}")
