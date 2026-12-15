"""ADR-009 轻量双链证据网管理（读写、节点存在性校验、反向链接查询与 Markdown 视图渲染）。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text, file_lock

ALLOWED_RELATIONS = frozenset({"supports", "contradicts", "depends_on", "falsifies"})
ALLOWED_GRADES = frozenset({"A", "B", "C"})

_RELATION_ZH = {
    "supports": "印证 (supports)",
    "contradicts": "矛盾冲突 (contradicts)",
    "depends_on": "依赖前提 (depends_on)",
    "falsifies": "证伪击穿 (falsifies)",
}


class EvidenceLinkError(ValueError):
    """双链证据索引损坏或校验失败时抛出。"""


def links_json_path(config: AppConfig) -> Path:
    return config.curated_kb_dir / "evidence_links.json"


def links_md_path(config: AppConfig) -> Path:
    return config.curated_kb_dir / "evidence_links_readable.md"


def load_evidence_links(config: AppConfig) -> dict[str, Any]:
    path = links_json_path(config)
    if not path.exists():
        return {"schema_version": "1.0.0", "updated_at": utc_now_iso(), "links": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise EvidenceLinkError(f"evidence_links.json 损坏 ({path}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        raise EvidenceLinkError(f"evidence_links.json 结构非法 ({path})")
    return data


def _atomic_write_text(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def _write_evidence_links_unlocked(
    config: AppConfig, doc: dict[str, Any], *, briefing_ids_by_ticker: dict[str, list[str]] | None = None
) -> tuple[Path, Path]:
    j_path = links_json_path(config)
    m_path = links_md_path(config)
    links = doc.get("links") or []
    tickers = sorted(
        t
        for t in ({l["source_ticker"] for l in links} | {l["target_ticker"] for l in links})
        if t and t != "THEME"
    )
    _atomic_write_text(j_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    _atomic_write_text(m_path, render_evidence_links_markdown(doc))
    for t in tickers:
        b_ids = (briefing_ids_by_ticker or {}).get(t, [])
        t_path = config.curated_kb_dir / t / "backlinks.md"
        _atomic_write_text(t_path, render_ticker_backlinks_markdown(doc, t, briefing_ids=b_ids))
    return j_path, m_path


def save_evidence_links(
    config: AppConfig, doc: dict[str, Any], *, briefing_ids_by_ticker: dict[str, list[str]] | None = None
) -> tuple[Path, Path]:
    with file_lock(config.curated_kb_dir / ".evidence_links.lock"):
        return _write_evidence_links_unlocked(config, doc, briefing_ids_by_ticker=briefing_ids_by_ticker)


def merge_and_save_evidence_links(
    config: AppConfig,
    raw_links: list[dict[str, Any]],
    anchor_catalog: dict[str, dict[str, str]],
    *,
    mandate_id: str,
    briefing_ids_by_ticker: dict[str, list[str]] | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """在单次文件锁内重载最新 evidence_links.json、合并新边并原子写回，避免长耗时推理期间丢失并发写入。"""
    with file_lock(config.curated_kb_dir / ".evidence_links.lock"):
        latest_doc = load_evidence_links(config)
        merged_doc, _, _ = validate_and_merge_links(
            latest_doc,
            raw_links,
            anchor_catalog,
            mandate_id=mandate_id,
        )
        j_path, m_path = _write_evidence_links_unlocked(
            config, merged_doc, briefing_ids_by_ticker=briefing_ids_by_ticker
        )
        return merged_doc, j_path, m_path


def _make_link_id(source_id: str, relation: str, target_id: str) -> str:
    raw = f"{source_id}|{relation}|{target_id}".encode("utf-8")
    return "lnk_" + hashlib.sha256(raw).hexdigest()[:12]


def validate_and_merge_links(
    existing_doc: dict[str, Any],
    raw_links: list[dict[str, Any]],
    anchor_catalog: dict[str, dict[str, str]],
    *,
    mandate_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """
    严格校验 LLM 生成的每一条双链：
      1. source_id 与 target_id 必须真实存在于确定性 anchor_catalog 中（禁止幻觉节点）；
      2. source_grade / target_grade 强制由确定性目录赋值，禁止 AI 擅自篡改信源等级；
      3. 按 (source_id, relation, target_id) 幂等合并进总边表。
    """
    now = utc_now_iso()
    accepted: list[dict[str, Any]] = []
    rejected: list[str] = []

    for idx, item in enumerate(raw_links):
        if not isinstance(item, dict):
            rejected.append(f"links[{idx}]: 非法对象")
            continue
        src_id = str(item.get("source_id") or "").strip()
        tgt_id = str(item.get("target_id") or "").strip()
        rel = str(item.get("relation") or "").strip().lower()
        rationale = str(item.get("rationale") or "").strip()

        if src_id not in anchor_catalog:
            rejected.append(f"links[{idx}]: 未知 source_id={src_id!r}")
            continue
        if tgt_id not in anchor_catalog:
            rejected.append(f"links[{idx}]: 未知 target_id={tgt_id!r}")
            continue
        if src_id == tgt_id:
            rejected.append(f"links[{idx}]: 自环无效 ({src_id})")
            continue
        if rel not in ALLOWED_RELATIONS:
            rejected.append(f"links[{idx}]: 非法 relation={rel!r}")
            continue
        if len(rationale) < 5:
            rejected.append(f"links[{idx}]: rationale 过短")
            continue

        src_meta = anchor_catalog[src_id]
        tgt_meta = anchor_catalog[tgt_id]
        accepted.append(
            {
                "link_id": _make_link_id(src_id, rel, tgt_id),
                "source_id": src_id,
                "source_ticker": src_meta["ticker"],
                "source_grade": src_meta["grade"],
                "source_label": src_meta["label"],
                "relation": rel,
                "target_id": tgt_id,
                "target_ticker": tgt_meta["ticker"],
                "target_grade": tgt_meta["grade"],
                "target_label": tgt_meta["label"],
                "rationale": rationale,
                "mandate_id": mandate_id,
                "created_at": now,
            }
        )

    by_id: dict[str, dict[str, Any]] = {
        lnk["link_id"]: lnk for lnk in (existing_doc.get("links") or []) if lnk.get("link_id")
    }
    for lnk in accepted:
        by_id[lnk["link_id"]] = lnk

    merged_doc = {
        "schema_version": "1.0.0",
        "updated_at": now,
        "links": sorted(
            by_id.values(),
            key=lambda x: (x["source_ticker"], x["relation"], x["source_id"], x["target_id"]),
        ),
    }
    return merged_doc, accepted, rejected


def query_links_for_anchor(links_doc: dict[str, Any], anchor_id: str) -> dict[str, list[dict[str, Any]]]:
    """查询指定 Anchor ID 的正向引用（outgoing）与反向链接（incoming backlinks）。"""
    all_links = links_doc.get("links") or []
    return {
        "outgoing": [l for l in all_links if l.get("source_id") == anchor_id],
        "incoming": [l for l in all_links if l.get("target_id") == anchor_id],
    }


def query_links_for_ticker(links_doc: dict[str, Any], ticker: str) -> dict[str, list[dict[str, Any]]]:
    """查询指定股票代码的全部正向与反向证据链（含跨公司关联链）。"""
    t = ticker.strip().upper()
    all_links = links_doc.get("links") or []
    return {
        "outgoing": [l for l in all_links if l.get("source_ticker") == t],
        "incoming": [l for l in all_links if l.get("target_ticker") == t],
        "cross_company": [
            l
            for l in all_links
            if (l.get("source_ticker") == t or l.get("target_ticker") == t)
            and l.get("source_ticker") != l.get("target_ticker")
        ],
    }


def _obs_ticker_link(ticker: str, anchor_id: str | None = None) -> str:
    if ticker == "THEME":
        label = anchor_id or "THEME"
        return f"[[03_curated_kb/evidence_links_readable#{label}|{label}]]"
    return f"[[04_owner_notes/{ticker}|{ticker}]]"


def _obs_kb_link(ticker: str) -> str:
    return f"[[03_curated_kb/{ticker}/knowledge_readable|{ticker} 定性档案]]"


def _obs_backlinks_link(ticker: str) -> str:
    return f"[[03_curated_kb/{ticker}/backlinks|{ticker} 证据链]]"


def render_ticker_backlinks_markdown(
    links_doc: dict[str, Any], ticker: str, *, briefing_ids: list[str] | None = None
) -> str:
    """为单家公司生成 Obsidian 专用双链与反向溯源页面，使图谱直接呈现公司间互联。"""
    t = ticker.strip().upper()
    q = query_links_for_ticker(links_doc, t)
    lines = [
        f"# {t} 证据双链与反向溯源",
        "",
        f"- **快速跳转**：{_obs_ticker_link(t)} | {_obs_kb_link(t)} | [[03_curated_kb/evidence_links_readable|全局双链总索引]] | [[README|Vault 首页]]",
    ]
    if briefing_ids:
        b_links = " · ".join(f"[[05_briefings/{bid}|{bid}]]" for bid in sorted(set(briefing_ids)))
        lines.append(f"- **相关决策简报**：{b_links}")

    lines.extend(["", "---", "", "## 1. 跨公司 / 主题枢纽关联（Theme Hub & Cross-Entity）"])
    if not q["cross_company"]:
        lines.append("- 暂无跨公司或主题枢纽关联边。")
    else:
        for l in q["cross_company"]:
            src_t, tgt_t = l["source_ticker"], l["target_ticker"]
            lines.append(
                f"- {_obs_ticker_link(src_t, l['source_id'])} (`[{l['source_grade']}] {l['source_id']}`) "
                f"—**{_RELATION_ZH.get(l['relation'], l['relation'])}**→ "
                f"{_obs_ticker_link(tgt_t, l['target_id'])} (`[{l['target_grade']}] {l['target_id']}`)  \n"
                f"  说明：{l['rationale']}"
            )

    lines.extend(["", "## 2. 本公司正向指向（Outgoing）"])
    if not q["outgoing"]:
        lines.append("- 无")
    else:
        for l in q["outgoing"]:
            tgt_t = l["target_ticker"]
            tgt_ref = _obs_ticker_link(tgt_t, l["target_id"]) if tgt_t != t else f"`{tgt_t}`"
            lines.append(
                f"- `[{l['source_grade']}] {l['source_id']}` → **{_RELATION_ZH.get(l['relation'], l['relation'])}** → "
                f"{tgt_ref} `[{l['target_grade']}] {l['target_id']}`：{l['rationale']}"
            )

    lines.extend(["", "## 3. 被引用与反向影响（Incoming Backlinks）"])
    if not q["incoming"]:
        lines.append("- 无")
    else:
        for l in q["incoming"]:
            src_t = l["source_ticker"]
            src_ref = _obs_ticker_link(src_t, l["source_id"]) if src_t != t else f"`{src_t}`"
            lines.append(
                f"- ← 来自 {src_ref} `[{l['source_grade']}] {l['source_id']}` "
                f"**{_RELATION_ZH.get(l['relation'], l['relation'])}** `[{l['target_grade']}] {l['target_id']}`：{l['rationale']}"
            )

    lines.append("")
    return "\n".join(lines)


def render_evidence_links_markdown(links_doc: dict[str, Any]) -> str:
    """生成人类可读 + 兼容 Obsidian 浏览的双链证据总索引（ADR-010 支持 Theme 枢纽分组）。"""
    links = links_doc.get("links") or []
    conflicts = [l for l in links if l.get("relation") in ("contradicts", "falsifies")]
    theme_links = [
        l for l in links if l.get("source_ticker") == "THEME" or l.get("target_ticker") == "THEME"
    ]
    direct_cross = [
        l
        for l in links
        if l.get("source_ticker") != l.get("target_ticker")
        and l.get("source_ticker") != "THEME"
        and l.get("target_ticker") != "THEME"
    ]

    lines = [
        "# 双链证据网总索引（Evidence Links & Backlinks）",
        "",
        f"- **更新时间**：`{links_doc.get('updated_at')}` | **导航**：[[README|Vault 首页]]",
        f"- **总证据边数**：`{len(links)}`（冲突/证伪 `{len(conflicts)}` 条 · Theme 枢纽边 `{len(theme_links)}` 条 · 直连跨公司 `{len(direct_cross)}` 条）",
        "- **信源分级**：`[A]` 审计/法定硬事实 · `[B]` 正式披露管理层口径/主题枢纽 · `[C]` 口头/前瞻/短样本推算",
        "",
        "---",
        "",
        "## 1. 冲突与证伪预警链（Conflicts & Falsification）",
    ]
    if not conflicts:
        lines.append("- 当前暂无冲突或证伪边。")
    else:
        for l in conflicts:
            lines.append(
                f"- **⚠️ {_obs_ticker_link(l['source_ticker'], l['source_id'])} `[{l['source_grade']}] {l['source_id']}` —[{_RELATION_ZH.get(l['relation'], l['relation'])}]→ {_obs_ticker_link(l['target_ticker'], l['target_id'])} `[{l['target_grade']}] {l['target_id']}`**  \n"
                f"  说明：{l['rationale']}"
            )

    # Section 2: Theme 枢纽（O(N) 扩展核心）
    theme_ids = sorted(
        {l["source_id"] for l in theme_links if l.get("source_ticker") == "THEME"}
        | {l["target_id"] for l in theme_links if l.get("target_ticker") == "THEME"}
    )
    lines.extend(["", "---", "", "## 2. 主题中继枢纽网（Theme Hubs · O(N) 跨公司拓扑）"])
    if not theme_ids:
        lines.append("- 当前暂无 Theme 枢纽边。")
    else:
        for tid in theme_ids:
            lines.append(f"### {tid}")
            for l in theme_links:
                if l["source_id"] == tid or l["target_id"] == tid:
                    lines.append(
                        f"- {_obs_ticker_link(l['source_ticker'], l['source_id'])} `[{l['source_grade']}] {l['source_id']}` "
                        f"—**{_RELATION_ZH.get(l['relation'], l['relation'])}**→ "
                        f"{_obs_ticker_link(l['target_ticker'], l['target_id'])} `[{l['target_grade']}] {l['target_id']}`  \n"
                        f"  说明：{l['rationale']}"
                    )
            lines.append("")

    # 按真实股票标的生成双向索引（正链 + 反链 Backlinks）
    tickers = sorted(
        t
        for t in ({l["source_ticker"] for l in links} | {l["target_ticker"] for l in links})
        if t and t != "THEME"
    )
    lines.extend(["", "---", "", "## 3. 按公司双向索引（Forward & Backlinks）"])
    for t in tickers:
        q = query_links_for_ticker(links_doc, t)
        lines.extend(
            [
                f"### {_obs_ticker_link(t)}（{_obs_kb_link(t)} · {_obs_backlinks_link(t)}）",
                "**正向指向（Outgoing）**：",
            ]
        )
        if not q["outgoing"]:
            lines.append("- 无")
        else:
            for l in q["outgoing"]:
                lines.append(
                    f"- `[{l['source_grade']}] {l['source_id']}` → **{_RELATION_ZH.get(l['relation'], l['relation'])}** → `[{l['target_grade']}] {l['target_id']}`：{l['rationale']}"
                )
        lines.append("\n**反向溯源（Incoming Backlinks — 谁依赖或反证了它）**：")
        if not q["incoming"]:
            lines.append("- 无")
        else:
            for l in q["incoming"]:
                lines.append(
                    f"- ← 被 `[{l['source_grade']}] {l['source_id']}` **{_RELATION_ZH.get(l['relation'], l['relation'])}** `[{l['target_grade']}] {l['target_id']}`：{l['rationale']}"
                )
        lines.append("")

    return "\n".join(lines)
