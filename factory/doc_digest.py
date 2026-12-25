from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_ORDINAL_PREFIX_RE = re.compile(r"第\s*$")
_HEADING_RE = re.compile(r"^(?:#{1,6}\s+\S|(?:[一二三四五六七八九十百]+[、.]|\d+(?:\.\d+)*[、.)])\s+\S)")
_TABLE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
_CUE_RE = re.compile(
    r"(?:注意|限制|例外|前提|但是|然而|仅限于?|仅在|仅支持|禁止|必须|不可|严禁|结论|总结|因此|关键|警告|风险|核心)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；\n])")

_SKIP_PLAIN_UNIT_RE = re.compile(
    r"^\s*(?:页|步|种|点|项|节|章|条|个|位|类|轮|版|幕|行|列|号|区|题|段|句|字|张|篇|次|名)"
)

_PERCENT_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*[%％]")
_CURRENCY_PREFIX_RE = re.compile(r"([¥$￥])\s*([\d,]+(?:\.\d+)?)\s*(万亿|亿|万)?")
_MONEY_SUFFIX_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(万亿|亿元|万元|亿|万)?\s*(美元|元|RMB|USD|CNY)(?![A-Za-z])")
_SCALE_NUM_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(万亿|亿|万)")
_RATIO_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*倍")
_DURATION_RE = re.compile(
    r"([\d,]+(?:\.\d+)?)\s*(毫秒|ms|秒钟|秒|分钟|min|小时|hr|h|s)(?![A-Za-z])",
    re.IGNORECASE,
)
_BYTES_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(TB|GB|MB|KB)(?![A-Za-z])", re.IGNORECASE)
_TECH_UNIT_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(GHz|MHz|kHz|Hz|fps|px|Gbps|Mbps|kbps|bps)(?![A-Za-z])", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年")
_VERSION_PREFIX_RE = re.compile(r"[vV]\s*$")
_DECIMAL_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+\.\d+)(?![A-Za-z0-9_.])")
_LARGE_INT_RE = re.compile(r"(?<![A-Za-z0-9_.,])(\d{1,3}(?:,\d{3})+|\d{3,})(?![A-Za-z0-9_.,])")


def _parse_number(raw: str) -> Optional[float]:
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _scale_factor(scale: str) -> float:
    if scale == "万亿":
        return 1e12
    if scale in ("亿", "亿元"):
        return 1e8
    if scale in ("万", "万元"):
        return 1e4
    return 1.0


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.4f}".rstrip("0").rstrip(".")


def _overlaps(span: Tuple[int, int], used: List[Tuple[int, int]]) -> bool:
    s, e = span
    return any(s < ue and e > us for us, ue in used)


def _is_ordinal_context(text: str, start: int) -> bool:
    prefix = text[max(0, start - 4) : start]
    return bool(_ORDINAL_PREFIX_RE.search(prefix))


def _is_version_context(text: str, start: int) -> bool:
    prefix = text[max(0, start - 2) : start]
    return bool(_VERSION_PREFIX_RE.search(prefix))


def _context_snippet(text: str, start: int, end: int, radius: int = 24) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    return re.sub(r"\s+", " ", text[lo:hi]).strip()


def extract_numeric_claims(text: str) -> List[Dict[str, Any]]:
    """Extract normalized numeric+unit claims, skipping trivial ordinals like `第 1 页`, `3 步`, `2 种`, `01`."""
    if not text:
        return []

    claims: List[Dict[str, Any]] = []
    used: List[Tuple[int, int]] = []

    def _add(span: Tuple[int, int], kind: str, value: float, unit: str, normalized: str) -> None:
        used.append(span)
        s, e = span
        claims.append(
            {
                "raw": text[s:e].strip(),
                "kind": kind,
                "value": value,
                "unit": unit,
                "normalized": normalized,
                "span": [s, e],
                "context": _context_snippet(text, s, e),
            }
        )

    # 1. Percentages
    for m in _PERCENT_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        val = _parse_number(m.group(1))
        if val is None:
            continue
        _add(span, "percent", val, "%", f"{_fmt_num(val)}%")

    # 2. Currency prefix (¥ / $ / ￥)
    for m in _CURRENCY_PREFIX_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(2))
        if base is None:
            continue
        sym = m.group(1)
        scale = m.group(3) or ""
        val = base * _scale_factor(scale)
        unit = "USD" if sym == "$" else "CNY"
        _add(span, "money", val, unit, f"{_fmt_num(val)}{unit}")

    # 3. Money suffix (元 / 万元 / 亿元 / 美元 / USD / RMB / CNY)
    for m in _MONEY_SUFFIX_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(1))
        if base is None:
            continue
        scale = m.group(2) or ""
        cur_raw = m.group(3)
        unit = "USD" if cur_raw in ("美元", "USD") else "CNY"
        val = base * _scale_factor(scale)
        _add(span, "money", val, unit, f"{_fmt_num(val)}{unit}")

    # 4. Years
    for m in _YEAR_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        val = _parse_number(m.group(1))
        if val is None:
            continue
        _add(span, "year", val, "年", f"{int(val)}年")

    # 5. Ratio / multiplier (倍)
    for m in _RATIO_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        val = _parse_number(m.group(1))
        if val is None:
            continue
        _add(span, "ratio", val, "倍", f"{_fmt_num(val)}倍")

    # 6. Duration (ms / s / 秒 / 分钟 / 小时)
    for m in _DURATION_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(1))
        if base is None:
            continue
        u = m.group(2).lower()
        if u in ("ms", "毫秒"):
            ms_val = base
        elif u in ("s", "秒", "秒钟"):
            ms_val = base * 1000.0
        elif u in ("min", "分钟"):
            ms_val = base * 60_000.0
        else:
            ms_val = base * 3_600_000.0
        _add(span, "duration", ms_val, "ms", f"{_fmt_num(ms_val)}ms")

    # 7. Storage size (KB / MB / GB / TB) normalized to KB
    for m in _BYTES_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(1))
        if base is None:
            continue
        u = m.group(2).upper()
        mult = {"KB": 1.0, "MB": 1024.0, "GB": 1024.0**2, "TB": 1024.0**3}[u]
        kb_val = base * mult
        _add(span, "bytes", kb_val, "KB", f"{_fmt_num(kb_val)}KB")

    # 8. Technical units (Hz / fps / px / Mbps ...)
    for m in _TECH_UNIT_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(1))
        if base is None:
            continue
        u = m.group(2).lower()
        _add(span, "tech", base, u, f"{_fmt_num(base)}{u}")

    # 9. Scale numbers (万 / 亿 / 万亿)
    for m in _SCALE_NUM_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]):
            continue
        base = _parse_number(m.group(1))
        if base is None:
            continue
        val = base * _scale_factor(m.group(2))
        _add(span, "number", val, "", _fmt_num(val))

    # 10. Standalone meaningful decimals (e.g. 0.3, 3.14; skips v1.2)
    for m in _DECIMAL_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]) or _is_version_context(text, span[0]):
            continue
        if _SKIP_PLAIN_UNIT_RE.match(text[span[1] :]):
            continue
        val = _parse_number(m.group(1))
        if val is None:
            continue
        _add(span, "decimal", val, "", _fmt_num(val))

    # 11. Large plain / comma-grouped integers (e.g. 1,000 / 12000; skips 01, 1, 2, 3, 第 100 页)
    for m in _LARGE_INT_RE.finditer(text):
        span = m.span()
        if _overlaps(span, used) or _is_ordinal_context(text, span[0]) or _is_version_context(text, span[0]):
            continue
        raw_num = m.group(1)
        if "," not in raw_num and raw_num.startswith("0"):
            continue
        if _SKIP_PLAIN_UNIT_RE.match(text[span[1] :]):
            continue
        val = _parse_number(raw_num)
        if val is None:
            continue
        # Plain 4-digit year numbers in text without "年" can still ground year mentions
        if 1900 <= val <= 2099 and "," not in raw_num:
            _add(span, "number_or_year", val, "", _fmt_num(val))
        else:
            _add(span, "number", val, "", _fmt_num(val))

    claims.sort(key=lambda c: c["span"][0])
    return claims


def _close(a: float, b: float, *, abs_tol: float = 0.05, rel_tol: float = 0.005) -> bool:
    return abs(a - b) <= max(abs_tol, max(abs(a), abs(b)) * rel_tol)


def _claim_matches_source(claim: Dict[str, Any], src_claims: List[Dict[str, Any]]) -> bool:
    kind = claim["kind"]
    val = float(claim["value"])
    unit = claim["unit"]

    for sc in src_claims:
        sk = sc["kind"]
        sv = float(sc["value"])
        su = sc["unit"]
        if kind == "percent":
            if sk == "percent" and _close(val, sv, abs_tol=0.05, rel_tol=0.002):
                return True
            if sk == "decimal" and 0.0 <= sv <= 1.0 and _close(val, sv * 100.0, abs_tol=0.05, rel_tol=0.002):
                return True
        elif kind == "decimal":
            if sk == "decimal" and _close(val, sv, abs_tol=0.005, rel_tol=0.002):
                return True
            if sk == "percent" and 0.0 <= val <= 1.0 and _close(val * 100.0, sv, abs_tol=0.05, rel_tol=0.002):
                return True
        elif kind == "year":
            if sk in ("year", "number_or_year") and abs(val - sv) < 0.01:
                return True
        elif kind == "number_or_year":
            if sk in ("year", "number_or_year", "number", "money") and abs(val - sv) < 0.01:
                return True
        elif kind == "number":
            if sk in ("number", "number_or_year", "money") and _close(val, sv, abs_tol=0.05, rel_tol=0.001):
                return True
        elif kind == "money":
            if sk == "money" and (not su or not unit or su == unit) and _close(val, sv, abs_tol=0.05, rel_tol=0.001):
                return True
            if sk in ("number", "number_or_year") and _close(val, sv, abs_tol=0.05, rel_tol=0.001):
                return True
        elif kind == "ratio":
            if sk == "ratio" and _close(val, sv, abs_tol=0.05, rel_tol=0.002):
                return True
        elif kind == "duration":
            if sk == "duration" and _close(val, sv, abs_tol=1.0, rel_tol=0.01):
                return True
        elif kind == "bytes":
            if sk == "bytes" and (
                _close(val, sv, abs_tol=0.5, rel_tol=0.01)
                or _close(val, sv * (1000.0 / 1024.0), abs_tol=0.5, rel_tol=0.01)
                or _close(val * (1000.0 / 1024.0), sv, abs_tol=0.5, rel_tol=0.01)
            ):
                return True
        elif kind == "tech":
            if sk == "tech" and su == unit and _close(val, sv, abs_tol=0.05, rel_tol=0.002):
                return True
    return False


def check_numeric_grounding(
    script_texts: List[Tuple[str, str]],
    source_docs: List[Tuple[str, str]],
) -> Dict[str, Any]:
    """Compare spoken numeric claims against source docs with normalization (`30%`/`0.3`, `1.2万`/`12000`, `1,000`/`1000`)."""
    source_claims: List[Dict[str, Any]] = []
    for _rel, body in source_docs:
        source_claims.extend(extract_numeric_claims(body or ""))

    matched: List[Dict[str, Any]] = []
    ungrounded: List[Dict[str, Any]] = []
    seen_ungrounded: set[Tuple[str, str]] = set()

    for location, text in script_texts:
        for claim in extract_numeric_claims(text or ""):
            if _claim_matches_source(claim, source_claims):
                matched.append(
                    {
                        "location": location,
                        "raw": claim["raw"],
                        "kind": claim["kind"],
                        "normalized": claim["normalized"],
                    }
                )
            else:
                dedup_key = (location, claim["normalized"])
                if dedup_key in seen_ungrounded:
                    continue
                seen_ungrounded.add(dedup_key)
                ungrounded.append(
                    {
                        "location": location,
                        "raw": claim["raw"],
                        "kind": claim["kind"],
                        "normalized": claim["normalized"],
                        "context": claim["context"],
                    }
                )

    total = len(matched) + len(ungrounded)
    ratio = round(len(matched) / total, 4) if total > 0 else 1.0
    return {
        "status": "needs_review" if ungrounded else "grounded",
        "total_claims": total,
        "matched_count": len(matched),
        "ungrounded_count": len(ungrounded),
        "grounded_ratio": ratio,
        "matched_claims": matched,
        "ungrounded_claims": ungrounded,
    }


def _extract_blocks(text: str) -> List[Dict[str, Any]]:
    """Split a document into structured blocks while deduplicating repeated boilerplate lines."""
    raw_lines = text.replace("\r\n", "\n").splitlines()
    blocks: List[Dict[str, Any]] = []
    seen_boilerplate: set[str] = set()

    buf: List[str] = []
    buf_kind = "body"

    def _flush() -> None:
        nonlocal buf, buf_kind
        if not buf:
            return
        body = "\n".join(buf).strip()
        buf = []
        if not body:
            buf_kind = "body"
            return
        blocks.append({"text": body, "kind": buf_kind})
        buf_kind = "body"

    for raw_line in raw_lines:
        stripped = raw_line.strip()
        if not stripped:
            _flush()
            continue

        norm_key = re.sub(r"\s+", " ", stripped)
        if len(norm_key) >= 12 and not _TABLE_ROW_RE.match(stripped):
            if norm_key in seen_boilerplate:
                continue
            seen_boilerplate.add(norm_key)

        if _TABLE_ROW_RE.match(stripped):
            if buf_kind != "table":
                _flush()
                buf_kind = "table"
            buf.append(stripped)
            continue

        if _HEADING_RE.match(stripped):
            _flush()
            blocks.append({"text": stripped, "kind": "heading"})
            continue

        if buf_kind == "table":
            _flush()
        buf.append(stripped)

    _flush()

    # Assign priorities and identify intro blocks
    non_heading_seen = 0
    scored: List[Dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        body = blk["text"]
        kind = blk["kind"]
        has_cue = bool(_CUE_RE.search(body))
        has_metric = bool(extract_numeric_claims(body))
        is_intro = False
        if kind != "heading":
            non_heading_seen += 1
            if non_heading_seen <= 2:
                is_intro = True

        if kind == "heading":
            priority = 100
        elif has_cue:
            priority = 95
        elif kind == "table":
            priority = 88
        elif has_metric:
            priority = 82
        elif is_intro:
            priority = 76
        else:
            priority = 25

        scored.append(
            {
                "order": idx,
                "text": body,
                "kind": kind,
                "priority": priority,
                "has_cue": has_cue,
                "has_metric": has_metric,
            }
        )
    return scored


def _condense_long_block(text: str, max_len: int) -> str:
    """Keep highest-signal sentences from an oversized block inside `max_len`."""
    if len(text) <= max_len:
        return text
    if max_len <= 0:
        return ""
    sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sents) <= 1:
        return text[:max_len]

    ranked = []
    for i, s in enumerate(sents):
        score = 10
        if _CUE_RE.search(s):
            score += 90
        if extract_numeric_claims(s):
            score += 60
        if i == 0:
            score += 40
        ranked.append((score, -i, i, s))
    ranked.sort(reverse=True)

    picked: List[Tuple[int, str]] = []
    used = 0
    for _score, _neg_i, i, s in ranked:
        add_len = len(s) + (1 if picked else 0)
        if used + add_len <= max_len:
            picked.append((i, s))
            used += add_len
        elif not picked:
            picked.append((i, s[:max_len]))
            break
    picked.sort(key=lambda x: x[0])
    return "\n".join(s for _, s in picked)[:max_len]


def _select_doc_digest(blocks: List[Dict[str, Any]], raw_text: str, budget: int) -> Tuple[str, int, int, bool]:
    """Select highest-signal blocks within `budget`, emitted in original document order."""
    if budget <= 0:
        return "", 0, 0, True
    if len(raw_text) <= budget:
        return raw_text, len(raw_text), len(blocks), False

    if not blocks:
        clipped = raw_text[:budget]
        return clipped, len(clipped), 0, True

    # Sort by priority desc, then earlier position asc.
    ranked = sorted(blocks, key=lambda b: (-b["priority"], b["order"]))
    chosen: Dict[int, Dict[str, Any]] = {}
    used = 0

    for blk in ranked:
        txt = blk["text"]
        sep = 2 if chosen else 0
        if used + sep + len(txt) <= budget:
            chosen[blk["order"]] = {"order": blk["order"], "text": txt}
            used += sep + len(txt)
        elif blk["priority"] >= 82 and (budget - used - sep) >= 40:
            room = budget - used - sep
            condensed = _condense_long_block(txt, room)
            if condensed:
                chosen[blk["order"]] = {"order": blk["order"], "text": condensed}
                used += sep + len(condensed)

    if not chosen:
        top = ranked[0]
        clipped = _condense_long_block(top["text"], budget)
        return clipped, len(clipped), 1, True

    ordered = [chosen[k]["text"] for k in sorted(chosen.keys())]
    joined = "\n\n".join(ordered)
    if len(joined) > budget:
        joined = joined[:budget]
    return joined, len(joined), len(ordered), True


def _allocate_budgets(lengths: List[int], available: int) -> List[int]:
    """Allocate `available` chars proportionally with a guaranteed per-document floor."""
    n = len(lengths)
    if n == 0 or available <= 0:
        return [0] * n
    if sum(lengths) <= available:
        return list(lengths)

    base_floor = max(400, available // (n * 3))
    if base_floor * n > available:
        base_floor = available // n

    budgets = [min(ln, base_floor) for ln in lengths]
    remaining = available - sum(budgets)

    while remaining > 0:
        needy = [i for i, ln in enumerate(lengths) if budgets[i] < ln]
        if not needy:
            break
        total_unmet = sum(lengths[i] - budgets[i] for i in needy)
        given = 0
        for i in needy:
            unmet = lengths[i] - budgets[i]
            share = max(1, (remaining * unmet) // total_unmet)
            add = min(unmet, share, remaining - given)
            if add > 0:
                budgets[i] += add
                given += add
            if given >= remaining:
                break
        if given == 0:
            break
        remaining -= given
    return budgets


def build_structured_source_digest(
    docs: List[Tuple[str, str]],
    *,
    max_chars: int = 18000,
) -> Dict[str, Any]:
    """Build a structured multi-document digest ensuring every document receives guaranteed coverage."""
    clean_docs = [(str(rel), str(body or "").strip()) for rel, body in docs if str(body or "").strip()]
    if not clean_docs:
        return {
            "digest_text": "",
            "sources_meta": [],
            "total_source_chars": 0,
            "digest_chars": 0,
            "coverage_by_source": {},
            "omitted_chars": 0,
            "numeric_tokens": [],
        }

    headers = [f"### 素材文件：{rel}\n" for rel, _ in clean_docs]
    header_overhead = sum(len(h) for h in headers) + max(0, len(clean_docs) - 1) * 2
    body_budget_total = max(0, int(max_chars) - header_overhead)
    lengths = [len(body) for _, body in clean_docs]
    budgets = _allocate_budgets(lengths, body_budget_total)

    sections: List[str] = []
    sources_meta: List[Dict[str, Any]] = []
    coverage_by_source: Dict[str, float] = {}
    all_numeric_tokens: List[Dict[str, Any]] = []
    seen_tokens: set[Tuple[str, str]] = set()
    included_raw_total = 0

    for (rel, body), header, budget in zip(clean_docs, headers, budgets):
        blocks = _extract_blocks(body)
        selected_text, included_chars, selected_count, truncated = _select_doc_digest(blocks, body, budget)
        sections.append(f"{header}{selected_text}")
        included_raw_total += included_chars
        ratio = round(min(1.0, included_chars / max(1, len(body))), 4)
        coverage_by_source[rel] = ratio

        doc_claims = extract_numeric_claims(body)
        for c in doc_claims:
            key = (rel, c["normalized"])
            if key in seen_tokens:
                continue
            seen_tokens.add(key)
            all_numeric_tokens.append(
                {
                    "source": rel,
                    "raw": c["raw"],
                    "kind": c["kind"],
                    "normalized": c["normalized"],
                }
            )

        sources_meta.append(
            {
                "path": rel,
                "raw_chars": len(body),
                "digest_chars": included_chars,
                "coverage_ratio": ratio,
                "selected_blocks": selected_count,
                "total_blocks": len(blocks),
                "truncated": truncated,
                "has_exceptions": any(b["has_cue"] for b in blocks),
                "numeric_count": len(doc_claims),
            }
        )

    digest_text = "\n\n".join(sections)
    if len(digest_text) > max_chars:
        digest_text = digest_text[:max_chars]

    total_source_chars = sum(lengths)
    return {
        "digest_text": digest_text,
        "sources_meta": sources_meta,
        "total_source_chars": total_source_chars,
        "digest_chars": len(digest_text),
        "coverage_by_source": coverage_by_source,
        "omitted_chars": max(0, total_source_chars - included_raw_total),
        "numeric_tokens": all_numeric_tokens,
    }
