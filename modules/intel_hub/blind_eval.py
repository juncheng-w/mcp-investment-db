"""Bidirectional entity + year anonymization blind evaluator for modules/intel_hub (V3.2).

Maps entities/tickers/aliases to `Entity_XXX` and masks years to `Year_T{offset}` in ALL
LLM-visible text and prompt headers (`Window:` / `published_at`). Inside the isolated
`runs/blind_eval_<ts>/blind.sqlite` sandbox, shifted valid ISO dates (`2088-MM-DD`, leap-safe)
preserve 7-day clustering. Disables `macro_bridge` and hard-aborts on `BlindEvalLeakError`.
"""

from __future__ import annotations

import calendar
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.llm_client import LlmClient

from .extractor import extract_window
from .models import RawIntelItem
from .rater import rate_window
from .schema import load_atomic_facts_for_window, load_raw_items_for_window, upsert_raw_items

_SHIFT_BASE_YEAR = 2088  # Leap year to preserve 02-29 inside 2017-2026 cycles.
_YEAR_RE = re.compile(r"(?<![\d$])(19\d{2}|20[0-9]\d)(?!\d)")
_DECIMAL_RATIO_RE = re.compile(r"(?<![A-Za-z0-9_.])-?(?:0|1)\.\d{2,4}(?!\d)")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MID_SENTENCE_PROPER_RE = re.compile(r"(?<=[a-z,;:]\s)([A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){0,2})\b")
_ANY_CAP_WORD_RE = re.compile(r"\b([A-Z][a-zA-Z]{2,})\b")

_ALLOW: frozenset[str] = frozenset(
    {
        "AI", "ML", "API", "CPU", "GPU", "TPU", "NPU", "HBM", "DRAM", "NAND", "SSD", "NVME",
        "PCIE", "DDR", "SOC", "ASIC", "FPGA", "LLM", "NLP", "RAG", "SAAS", "PAAS", "IAAS",
        "EV", "AR", "VR", "XR", "OS", "SDK", "SQL", "HTTP", "HTTPS", "JSON", "XML", "TLS", "SSL",
        "IPO", "SEC", "FTC", "DOJ", "FDA", "FCC", "BIS", "FERC", "OCC", "FDIC", "EPA", "CMS",
        "EU", "UK", "US", "USA", "UN", "NATO", "WHO", "GDP", "PCE", "CPI", "VIX", "UST", "FX",
        "VC", "PE", "ARR", "MRR", "EBITDA", "EPS", "ROI", "ROIC", "FCF", "CAPEX", "OPEX", "B2B",
        "SMB", "IT", "HR", "PR", "USD", "EUR", "GBP", "JPY", "CNY", "LLC", "INC", "CORP",
        "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "SEPT", "OCT", "NOV", "DEC",
        "JANUARY", "FEBRUARY", "MARCH", "APRIL", "JUNE", "JULY", "AUGUST", "SEPTEMBER",
        "OCTOBER", "NOVEMBER", "DECEMBER", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY",
        "FRIDAY", "SATURDAY", "SUNDAY", "SERIES", "PHASE", "QUARTER", "ANNUAL", "FEDERAL",
        "NATIONAL", "GLOBAL", "INTERNATIONAL", "PROPOSED", "FINAL", "RULE", "ORDER", "ACT",
        "BILL", "NOTICE", "REPORT", "STUDY", "SURVEY", "GROUP", "SYSTEM", "SYSTEMS", "CLOUD",
        "DATA", "NETWORK", "SERVER", "SOFTWARE", "HARDWARE", "MEMORY", "STORAGE", "CHIP", "CHIPS",
        "THE", "THIS", "THAT", "THESE", "THOSE", "WITH", "FROM", "AFTER", "BEFORE", "UNDER",
        "OVER", "INTO", "WHILE", "WHEN", "WHERE", "HOWEVER", "MEANWHILE", "ALSO", "SUCH", "FIRST",
        "SECOND", "THIRD", "NEW", "KEY", "MAJOR", "HIGH", "LOW", "NEXT", "LAST", "BOTH", "ALL",
        "ENTITY", "YEAR", "YEARS", "MONTH", "MONTHS", "DAYS", "DAY", "WEEK", "WINDOW", "ITEMS",
        "NONE", "COMPANY", "MARKET", "MARKETS", "TECH", "ENERGY", "HOW", "FOR", "SINCE", "WHAT",
        "WHY", "WHO", "MANY", "MUCH", "MORE", "MOST", "SOME", "ANY", "ONLY", "EVEN", "STILL",
        "JUST", "BACK", "LIKE", "MAKE", "MADE", "ONTO", "UPON", "WITHOUT", "ABOUT", "BETWEEN",
        "THROUGH", "DURING", "USING", "USED", "SHOW", "NEWS", "BLOG", "POST", "PAGE", "SITE",
        "HOME", "READ", "VIEW", "TIME", "TODAY", "LIVE", "FREE", "OPEN", "FULL", "FAST", "REAL",
        "BEST", "GOOD", "BAD", "BIG", "TOP", "END", "ONE", "TWO", "THREE", "FOUR", "FIVE",
        "SIX", "SEVEN", "EIGHT", "NINE", "TEN", "DOES", "DID", "CAN", "MIGHT", "MUST", "SHALL",
        "SHOULD", "WOULD", "COULD", "WILL", "HAVE", "HAS", "HAD", "BEEN", "BEING", "HERE",
        "THERE", "THEN", "THAN", "ELSE", "VERY", "WELL", "EACH", "EVERY", "OTHER", "OUT", "OFF",
        "NOT", "NOW", "YET", "BUT", "AND", "ARE", "WAS", "WERE", "HIS", "HER", "ITS", "OUR",
        "YOUR", "THEIR", "GET", "GOT", "SET", "PUT", "USE", "SAID", "SAYS", "REPORTED",
        "REVEALED", "CALLED", "NAMED", "FOUND", "HELP", "WORK", "WORKS", "LIFE", "CASE", "CASES",
        "PART", "PARTS", "TYPE", "TYPES", "CODE", "TOOL", "TOOLS", "TEAM", "PLAN", "PLANS",
        "DEAL", "COST", "RATE", "SIZE", "LINE", "LIST", "TEST", "TRIAL", "USER", "USERS",
        "MODEL", "MODELS", "DEVICE", "DEVICES", "LAUNCH", "LAUNCHES", "UPDATE", "UPDATES",
        "RELEASE", "RELEASES", "RESEARCH", "SCIENCE", "SCIENCES", "SECURITY", "PRIVACY",
        "DIGITAL", "MOBILE", "SERVERS", "ONLINE", "SECTOR", "INDUSTRY", "PUBLIC", "PRIVATE",
        "CAPITAL", "VENTURE", "VENTURES", "PARTNERS", "HOLDINGS", "AGENCY", "OFFICE", "DEPT",
        "COURT", "BOARD", "SENATE", "HOUSE", "STATE", "STATES", "CITY", "COUNTY", "COUNTRY",
        "REGION", "WORLD", "PRESIDENT", "EXECUTIVE", "CHIEF", "DIRECTOR", "FOUNDER", "OFFICER",
        "COMMENTS", "COMMENT", "POINTS", "DISCUSSION", "REFERENCING", "ARTICLE", "ARTICLES",
        "STORY", "STORIES", "DAILY", "ROUNDUP", "WATCH", "ALERT", "NOTE", "NOTES", "INDEX",
        "CHECK", "GUIDE", "VIDEO", "PODCAST", "LISTEN", "INTERVIEW", "ANALYSIS", "OPINION",
        "FEATURE", "FEATURES", "PROJECT", "PROJECTS", "PLATFORM", "SERVICE", "SERVICES",
        "PRODUCT", "PRODUCTS", "WEB", "COM", "ORG", "GOV", "EDU", "WWW", "URL", "ASK",
        "FOUNDATION", "CENTER", "COMPUTE", "TRAINING", "INFERENCE", "CAPACITY", "DEMAND",
        "CYCLE", "ENTERPRISE", "EQUIPMENT", "CONTROL", "PROCESS", "LOGIC", "STACK",
        "SWITCH", "GRID", "THERMAL", "COOLING", "MECHANICAL", "ELECTRICAL", "DATABASE",
        "HOSTING", "EXPORT", "EFFICIENCY", "SHOCK", "POWER",
    }
)
_GENERIC_ALIASES: tuple[str, ...] = (
    "S&P 500", "Nasdaq", "NYSE", "Dow Jones", "Russell 2000", "Silicon Valley",
    "Wall Street", "European Commission", "United States", "European Union",
)
_SUFFIX_RE = re.compile(
    r"(?:,?\s+(?:Inc\.?|Corp\.?|Corporation|Ltd\.?|Limited|PLC|N\.V\.?|S\.A\.?|Holdings|Group|"
    r"Platforms|Technology|Technologies|Sciences?|Biosciences?|Therapeutics?|Semiconductors?|"
    r"Pharmaceuticals?|Electronics?|Networks?)|\.com)$",
    re.IGNORECASE,
)


class BlindEvalLeakError(RuntimeError):
    """Raised when leak scanner detects any residual entity, ticker, or 4-digit year."""


def _strip_corporate_stems(name: str) -> list[str]:
    stems = [name]
    cur = name
    for _ in range(3):
        nxt = _SUFFIX_RE.sub("", cur).strip(" ,.")
        if nxt == cur:
            break
        cur = nxt
        if len(cur) >= 4:
            stems.append(cur)
    return stems


def _load_company_names_ro(metrics_db_path: Path | None) -> list[str]:
    if metrics_db_path is None or not metrics_db_path.is_file():
        return []
    conn = sqlite3.connect(f"{metrics_db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute("SELECT ticker, name FROM companies").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    names: list[str] = []
    for ticker, name in rows:
        t, n = str(ticker or "").strip(), str(name or "").strip()
        if len(t) >= 2:
            names.append(t)
        if len(n) >= 3:
            names.extend(_strip_corporate_stems(n))
    return names


def _is_short_ticker(ent: str) -> bool:
    return len(ent) <= 4 and ent.isupper() and ent.isalpha()


class TextAnonymizer:
    """Single-pass longest-first entity & leap-safe relative-year anonymizer."""

    def __init__(self, base_year: int, entities: list[str] | None = None) -> None:
        if int(base_year) == _SHIFT_BASE_YEAR:
            raise ValueError(f"base_year cannot equal shift base {_SHIFT_BASE_YEAR}")
        self.base_year = int(base_year)
        self.entity_to_token: dict[str, str] = {}
        self.token_to_entity: dict[str, str] = {}
        self._sorted_keys: list[str] = []
        self._ci_pattern: re.Pattern[str] | None = None
        self._cs_pattern: re.Pattern[str] | None = None
        self._ci_lookup: dict[str, str] = {}
        self._register_many(list(_GENERIC_ALIASES) + list(entities or []))

    def _register_many(self, candidates: list[str]) -> None:
        seen_low = {k.lower() for k in self.entity_to_token}
        clean: list[str] = []
        for raw in candidates:
            s0 = " ".join(str(raw or "").split()).strip(" ,;:'\"()")
            for s in _strip_corporate_stems(s0):
                if len(s) < 2 or s.upper() in _ALLOW or re.fullmatch(r"\d+", s):
                    continue
                if s.startswith(("Entity_", "Year_T")) or s.lower() in seen_low:
                    continue
                seen_low.add(s.lower())
                clean.append(s)
        clean.sort(key=len, reverse=True)
        idx = len(self.entity_to_token) + 1
        for ent in clean:
            tok = f"Entity_{idx:03d}"
            self.entity_to_token[ent] = tok
            self.token_to_entity[tok] = ent
            idx += 1
        self._sorted_keys = sorted(self.entity_to_token.keys(), key=len, reverse=True)
        cs_keys = [k for k in self._sorted_keys if _is_short_ticker(k)]
        ci_keys = [k for k in self._sorted_keys if not _is_short_ticker(k)]
        self._ci_lookup = {k.lower(): self.entity_to_token[k] for k in ci_keys}
        self._cs_pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in cs_keys) + r")(?!\w)") if cs_keys else None
        self._ci_pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in ci_keys) + r")(?!\w)", re.IGNORECASE) if ci_keys else None

    def harvest_from_texts(self, texts: list[str]) -> None:
        """Harvest mid-sentence capitalized proper nouns so unlisted startups are also masked."""
        found: list[str] = []
        for txt in texts:
            for m in _MID_SENTENCE_PROPER_RE.finditer(str(txt or "")):
                phrase = m.group(1).strip()
                if all(w.upper() in _ALLOW for w in phrase.split()):
                    continue
                if len(phrase) >= 3 and not phrase.startswith(("Entity_", "Year_T")):
                    found.append(phrase)
        self._register_many(found)

    def _year_token(self, year_int: int) -> str:
        delta = year_int - self.base_year
        if abs(year_int - _SHIFT_BASE_YEAR) <= 15:
            delta = year_int - _SHIFT_BASE_YEAR
        return "Year_T0" if delta == 0 else f"Year_T{delta:+d}"

    def anonymize(self, text: str) -> str:
        # Strip raw URLs first so slugified brand/product names inside links never leak context.
        out = _URL_RE.sub("[URL]", str(text or ""))
        if self._ci_pattern is not None:
            out = self._ci_pattern.sub(lambda m: self._ci_lookup[m.group(1).lower()], out)
        if self._cs_pattern is not None:
            out = self._cs_pattern.sub(lambda m: self.entity_to_token[m.group(1)], out)
        return _YEAR_RE.sub(lambda m: self._year_token(int(m.group(1))), out)

    def shift_iso_date(self, iso_date: str) -> str:
        """Shift YYYY-MM-DD to valid leap-safe ISO year around 2088 for 7-day clustering."""
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(iso_date or "")[:10])
        if not m:
            return str(iso_date or "")[:10]
        ty = _SHIFT_BASE_YEAR + (int(m.group(1)) - self.base_year)
        mo, dy = m.group(2), m.group(3)
        if mo == "02" and dy == "29" and not calendar.isleap(ty):
            dy = "28"
        return f"{ty:04d}-{mo}-{dy}"

    def scan_for_leaks(self, text: str) -> list[str]:
        """Return any unmasked 4-digit years (incl. shift year) or mapped entities/tickers."""
        raw, leaks = str(text or ""), []
        for ym in _YEAR_RE.findall(_DECIMAL_RATIO_RE.sub("RATIO", raw)):
            leaks.append(f"year:{ym}")
        if self._ci_pattern is not None:
            for m in self._ci_pattern.finditer(raw):
                leaks.append(f"entity:{m.group(1)}")
                if len(leaks) >= 20:
                    return leaks
        if self._cs_pattern is not None:
            for m in self._cs_pattern.finditer(raw):
                leaks.append(f"ticker:{m.group(1)}")
                if len(leaks) >= 20:
                    return leaks
        return leaks

    def measure_residual_proper_noun_rate(self, anonymized_text: str) -> float:
        """Non-circular estimate: unmasked Capitalized words (incl. sentence-start) / content words."""
        tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9_]*\b", str(anonymized_text or ""))
        content = [t for t in tokens if not t.startswith(("Entity_", "Year_T"))]
        if not content:
            return 0.0
        flagged = sum(1 for t in content if _ANY_CAP_WORD_RE.fullmatch(t) and t.upper() not in _ALLOW)
        return round(flagged / len(content), 4)

    def mapping_payload(self) -> dict[str, Any]:
        return {"base_year": self.base_year, "shift_base_year": _SHIFT_BASE_YEAR, "entity_count": len(self.entity_to_token), "token_to_entity": self.token_to_entity}


class _BlindPromptLlmWrapper:
    """Masks shifted ISO prompt dates (2088-MM-DD -> Year_T0-MM-DD) and scans only dynamic sections."""

    def __init__(self, inner: Any, anon: TextAnonymizer) -> None:
        self._inner = inner
        self._anon = anon

    def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None) -> Any:
        # Mask ONLY `Window:` header and `"published_at":` lines so hex `item_id` digests stay intact.
        masked_lines: list[str] = []
        scan_chunks: list[str] = []
        in_items = False
        for line in user_prompt.splitlines():
            if line.startswith("Window: "):
                ml = _YEAR_RE.sub(lambda m: self._anon._year_token(int(m.group(1))), line)
                masked_lines.append(ml)
                scan_chunks.append(ml)
                continue
            if line.startswith("Items to classify"):
                in_items = True
                masked_lines.append(line)
                continue
            if in_items and '"published_at":' in line:
                ml = _YEAR_RE.sub(lambda m: self._anon._year_token(int(m.group(1))), line)
                masked_lines.append(ml)
                scan_chunks.append(ml)
                continue
            masked_lines.append(line)
            if in_items and '"item_id":' not in line:
                scan_chunks.append(line)
        masked_prompt = "\n".join(masked_lines)
        leaks = self._anon.scan_for_leaks("\n".join(scan_chunks))
        if leaks:
            raise BlindEvalLeakError(f"Leak detected in outbound LLM prompt: {leaks[:5]}")
        return self._inner.chat_json(tier, system_prompt, masked_prompt, max_tokens=max_tokens, privacy_scope=privacy_scope)


def _avg_ranks(values: list[float]) -> list[float]:
    n = len(values)
    indexed = sorted(range(n), key=lambda i: values[i], reverse=True)
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[indexed[j + 1]] == values[indexed[i]]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k]] = avg_r
        i = j + 1
    return ranks


def _spearman(scores_a: dict[str, float], scores_b: dict[str, float]) -> float | None:
    keys = sorted(set(scores_a) & set(scores_b))
    if len(keys) < 2:
        return None
    ra, rb = _avg_ranks([scores_a[k] for k in keys]), _avg_ranks([scores_b[k] for k in keys])
    mean_r = (len(keys) + 1) / 2.0
    num = sum((a - mean_r) * (b - mean_r) for a, b in zip(ra, rb))
    den_a = math.sqrt(sum((a - mean_r) ** 2 for a in ra))
    den_b = math.sqrt(sum((b - mean_r) ** 2 for b in rb))
    if den_a == 0.0 or den_b == 0.0:
        return None
    return round(num / (den_a * den_b), 4)


def run_blind_eval(
    config: AppConfig,
    source_db_path: Path,
    start_date: str,
    end_date: str,
    *,
    llm_client: Any = None,
    out_dir: Path | None = None,
    batch_size: int = 8,
) -> dict[str, Any]:
    """Run unblinded vs anonymized dual-track consistency eval strictly inside runs/."""
    s_day, e_day = start_date[:10], end_date[:10]
    raw_items = load_raw_items_for_window(source_db_path, s_day, e_day, statuses=("extracted", "pending", "discarded", "rejected"))
    if not raw_items:
        raise ValueError(f"No raw items found in {source_db_path} for {s_day}..{e_day}")

    base_facts = load_atomic_facts_for_window(source_db_path, s_day, e_day)
    harvested = _load_company_names_ro(config.metrics_db_path)
    for bf in base_facts:
        try:
            ents = json.loads(str(bf.get("entities_json") or "[]"))
            if isinstance(ents, list):
                harvested.extend(str(e) for e in ents if str(e).strip())
        except json.JSONDecodeError:
            continue

    anon = TextAnonymizer(int(s_day[:4]), harvested)
    anon.harvest_from_texts([f"{r['title']}. {r['body_text']}" for r in raw_items])

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    runs_root = config.runs_dir.resolve()
    run_dir = (out_dir or (runs_root / f"blind_eval_{ts}")).resolve()
    if runs_root not in run_dir.parents:
        raise ValueError(f"blind_eval out_dir must stay inside runs_dir ({runs_root}): {run_dir}")
    run_dir.mkdir(parents=True, exist_ok=True)
    blind_db = run_dir / "blind.sqlite"

    blind_items: list[RawIntelItem] = []
    anon_corpus: list[str] = []
    for r in raw_items:
        a_title, a_body = anon.anonymize(str(r["title"])), anon.anonymize(str(r["body_text"]))
        leaks = anon.scan_for_leaks(f"{a_title} {a_body}")
        if leaks:
            raise BlindEvalLeakError(f"Anonymization leak in {r['item_id']}: {leaks[:5]}")
        anon_corpus.append(f"{a_title}. {a_body}")
        blind_items.append(RawIntelItem(
            item_id=str(r["item_id"]), source_provider=str(r["source_provider"]), source_grade=str(r["source_grade"]),
            published_at=anon.shift_iso_date(str(r["published_at"])), fetched_at=anon.shift_iso_date(str(r["fetched_at"])),
            url="", title=a_title, body_text=a_body, engagement_score=r.get("engagement_score"), meta_json="{}",
        ))
    upsert_raw_items(blind_db, blind_items)
    atomic_write_text(run_dir / "mapping.json", json.dumps(anon.mapping_payload(), ensure_ascii=False, indent=2) + "\n")

    s_shift, e_shift = anon.shift_iso_date(s_day), anon.shift_iso_date(e_day)
    wrapped_llm = _BlindPromptLlmWrapper(llm_client or LlmClient(config), anon)
    ext_report = extract_window(config, blind_db, s_shift, e_shift, batch_size=batch_size, dry_run=False, llm_client=wrapped_llm, report_dir=run_dir / "extract")  # type: ignore[arg-type]
    base_rated = rate_window(source_db_path, s_day, e_day, save=False, macro_db_path=None)
    blind_rated = rate_window(blind_db, s_shift, e_shift, save=False, macro_db_path=None)

    base_scores = {c["wind_slug"]: float(c["net_index"]) for c in base_rated["track_cards"]}
    blind_scores = {c["wind_slug"]: float(c["net_index"]) for c in blind_rated["track_cards"]}
    base_top3, blind_top3 = [c["wind_slug"] for c in base_rated["track_cards"][:3]], [c["wind_slug"] for c in blind_rated["track_cards"][:3]]
    base_top5, blind_top5 = [c["wind_slug"] for c in base_rated["track_cards"][:5]], [c["wind_slug"] for c in blind_rated["track_cards"][:5]]
    base_by_item = {str(f["item_id"]): f for f in base_facts}
    blind_by_item = {str(f["item_id"]): f for f in load_atomic_facts_for_window(blind_db, s_shift, e_shift)}
    shared_ids = sorted(set(base_by_item) & set(blind_by_item))
    residual_rate = anon.measure_residual_proper_noun_rate(" ".join(anon_corpus))

    summary = {
        "window": f"{s_day}..{e_day}", "source_db": str(source_db_path), "run_dir": str(run_dir),
        "items_anonymized": len(blind_items), "entities_masked": len(anon.entity_to_token),
        "residual_proper_noun_rate": residual_rate, "blind_extracted": ext_report["stats"]["extracted"],
        "shared_extracted_items": len(shared_ids), "spearman_net_index": _spearman(base_scores, blind_scores),
        "top3_overlap": len(set(base_top3) & set(blind_top3)), "top5_overlap": len(set(base_top5) & set(blind_top5)),
        "base_top5": base_top5, "blind_top5": blind_top5,
        "direction_agreement": round(sum(1 for i in shared_ids if base_by_item[i]["direction_for_wind"] == blind_by_item[i]["direction_for_wind"]) / len(shared_ids), 4) if shared_ids else None,
        "impact_scope_agreement": round(sum(1 for i in shared_ids if base_by_item[i]["impact_scope"] == blind_by_item[i]["impact_scope"]) / len(shared_ids), 4) if shared_ids else None,
        "wind_slug_agreement": round(sum(1 for i in shared_ids if base_by_item[i]["wind_slug"] == blind_by_item[i]["wind_slug"]) / len(shared_ids), 4) if shared_ids else None,
    }
    atomic_write_text(run_dir / "comparison.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    md = "\n".join([
        f"# Blind Eval Comparison ({s_day} .. {e_day})", "",
        f"- **Items Anonymized**: `{summary['items_anonymized']}` | **Entities Masked**: `{summary['entities_masked']}` | **Residual Proper-Noun Rate**: `{residual_rate:.2%}`",
        f"- **Shared Extracted Items**: `{summary['shared_extracted_items']}` | **Macro Bridge**: `disabled` (zero date leak)",
        f"- **Spearman (Common Tracks)**: `{summary['spearman_net_index']}` | **Top-3 Overlap**: `{summary['top3_overlap']}/3` | **Top-5 Overlap**: `{summary['top5_overlap']}/5`",
        f"- **Direction Agreement**: `{summary['direction_agreement']}` | **Scope Agreement**: `{summary['impact_scope_agreement']}` | **Wind Slug Agreement**: `{summary['wind_slug_agreement']}`", "",
        f"- **Unblinded Top-5**: `{', '.join(base_top5)}`",
        f"- **Blind Top-5**: `{', '.join(blind_top5)}`", "",
        "> Mapping table stored strictly in `mapping.json` inside `runs/` (never written to SQLite or Git).",
    ]) + "\n"
    atomic_write_text(run_dir / "comparison.md", md)
    return summary
