"""Standalone Multi-Document Cross-Compare & Folder Q&A (hybrid pypdf + OCR + llm_router).

Reads local documents cleanly without opening viewer windows, computes fast local
page-aware text & diffs across 2+ files or filtered folder sets, and synthesizes
concise answers via Groq/Gemini (`FOLDER_QA_PROVIDER`) with offline diff fallback.
"""

from __future__ import annotations

import concurrent.futures
import difflib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

import disk_assistant
import llm_router

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

_CACHE_LOCK = threading.RLock()
_DOC_TEXT_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CACHE_MAX = 64

_MAX_PDF_PAGES = 30
_MIN_PDF_TEXT_CHARS = 40
_DEFAULT_MAX_FILES = 6
_MAX_FILES_CAP = 10

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "what", "when", "where",
    "which", "who", "whom", "whose", "how", "are", "was", "were", "have", "has",
    "had", "does", "did", "can", "could", "would", "should", "will", "compare",
    "between", "across", "files", "file", "pdfs", "pdf", "docs", "documents",
    "document", "folder", "downloads", "desktop", "pictures", "check", "find",
    "tell", "show", "about", "changed", "changes", "difference", "differences",
    "diff", "versus", "vs", "mentioned", "mention", "inside", "both", "all", "my",
    "our", "your", "any", "into", "onto", "only",
})


def clear_cache() -> None:
    """Clear the extracted document text cache."""
    with _CACHE_LOCK:
        _DOC_TEXT_CACHE.clear()


def _extract_pdf_via_pypdf(path: str, *, max_pages: int = _MAX_PDF_PAGES) -> dict[str, Any] | None:
    """Fast local digital text extraction from PDFs using pypdf."""
    try:
        import pypdf  # type: ignore
    except Exception:
        return None

    try:
        reader = pypdf.PdfReader(path)
        if getattr(reader, "is_encrypted", False):
            try:
                res_dec = reader.decrypt("")
                if not res_dec:
                    return {
                        "ok": False,
                        "path": path,
                        "name": os.path.basename(path),
                        "error": f"'{os.path.basename(path)}' is password-protected.",
                    }
            except Exception:
                return {
                    "ok": False,
                    "path": path,
                    "name": os.path.basename(path),
                    "error": f"'{os.path.basename(path)}' is password-protected.",
                }
        total_pages = len(reader.pages)
        take_pages = min(total_pages, max_pages)
        page_blocks: list[str] = []
        for idx in range(take_pages):
            try:
                raw_pg = str(reader.pages[idx].extract_text() or "")
            except Exception:
                raw_pg = ""
            clean_pg = "\n".join(ln.strip() for ln in raw_pg.splitlines() if ln.strip()).strip()
            if clean_pg:
                page_blocks.append(f"[Page {idx + 1}]\n{clean_pg}")
        joined = "\n\n".join(page_blocks).strip()
        usable_chars = len(re.findall(r"[A-Za-z0-9\u0c00-\u0c7f]", joined))
        if usable_chars < _MIN_PDF_TEXT_CHARS:
            return None
        return {
            "ok": True,
            "path": path,
            "name": os.path.basename(path),
            "ext": ".pdf",
            "via": "pypdf",
            "pages": total_pages,
            "pages_read": take_pages,
            "text": joined,
            "truncated": total_pages > take_pages,
        }
    except Exception:
        return None


def extract_document_text(
    path: str,
    *,
    question: str = "",
    max_chars: int = 24000,
    local_ocr_fn: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    """Extract clean text from a single file without opening any app window."""
    if not path or not os.path.isfile(path):
        return {"ok": False, "path": path, "name": os.path.basename(path or ""), "error": f"File not found: {path}"}
    if disk_assistant.is_sensitive_file(path):
        return {"ok": False, "path": path, "name": os.path.basename(path), "error": "Refused to read protected secret file."}

    cache_key: tuple[str, int, int] | None = None
    try:
        st = os.stat(path)
        cache_key = (os.path.normcase(os.path.abspath(path)), int(st.st_mtime), int(st.st_size))
        with _CACHE_LOCK:
            hit = _DOC_TEXT_CACHE.get(cache_key)
            if isinstance(hit, dict) and hit.get("ok"):
                out_h = dict(hit)
                out_h["cached"] = True
                return out_h
    except OSError:
        cache_key = None

    ext = os.path.splitext(path)[1].lower()
    out: dict[str, Any] | None = None

    if ext == ".pdf":
        pypdf_res = _extract_pdf_via_pypdf(path)
        if pypdf_res is not None:
            if not pypdf_res.get("ok"):
                return pypdf_res
            out = pypdf_res
        elif callable(local_ocr_fn):
            try:
                ocr_lines = local_ocr_fn(path) or []
                ocr_txt = "\n".join(str(ln).strip() for ln in ocr_lines if str(ln).strip()).strip()
                if ocr_txt:
                    out = {
                        "ok": True,
                        "path": path,
                        "name": os.path.basename(path),
                        "ext": ".pdf",
                        "via": "local_ocr",
                        "pages": None,
                        "pages_read": None,
                        "text": ocr_txt,
                        "truncated": False,
                    }
            except Exception:
                out = None

    if out is None:
        rd = disk_assistant.read_file_content(
            path,
            question=question,
            max_chars=max_chars,
            local_ocr_fn=local_ocr_fn,
            timeout=8.0,
        )
        if not rd.get("ok"):
            return {
                "ok": False,
                "path": path,
                "name": os.path.basename(path),
                "ext": ext,
                "error": str(rd.get("error") or f"Could not read {os.path.basename(path)}."),
            }
        out = {
            "ok": True,
            "path": path,
            "name": str(rd.get("name") or os.path.basename(path)),
            "ext": ext,
            "via": str(rd.get("via") or "disk_assistant"),
            "pages": rd.get("pages"),
            "pages_read": None,
            "text": str(rd.get("content") or ""),
            "truncated": bool(rd.get("truncated", False)),
        }

    if cache_key is not None and out.get("ok") and out.get("text"):
        with _CACHE_LOCK:
            if len(_DOC_TEXT_CACHE) >= _CACHE_MAX:
                oldest = next(iter(_DOC_TEXT_CACHE))
                _DOC_TEXT_CACHE.pop(oldest, None)
            _DOC_TEXT_CACHE[cache_key] = dict(out)

    return out


def _resolve_named_file(
    item_query: str,
    *,
    used_paths: set[str],
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
    extra_roots: list[str] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    raw = str(item_query or "").strip().strip('"').strip("'")
    if not raw:
        return None, "Empty file name."
    if os.path.isfile(raw):
        if disk_assistant.is_sensitive_file(raw):
            return None, f"Refused to read protected secret file '{raw}'."
        norm_p = os.path.normcase(os.path.abspath(raw))
        if norm_p in used_paths:
            return None, None
        used_paths.add(norm_p)
        return {"name": os.path.basename(raw), "path": os.path.abspath(raw)}, None

    best, hits = disk_assistant.find_best_file(
        query=raw,
        file_type=file_type,
        time_filter=time_filter,
        folder=folder,
        extra_roots=extra_roots,
    )
    pool: list[dict[str, Any]] = []
    if best is not None:
        pool.append(best)
    for h in (hits or ()):
        if h not in pool:
            pool.append(h)
    if not pool:
        pool = disk_assistant.search_files(
            query=raw,
            file_type=file_type,
            time_filter=time_filter,
            folder=folder,
            limit=8,
            extra_roots=extra_roots,
        )
    for cand in pool:
        cp = str(cand.get("path") or "")
        if not cp or not os.path.isfile(cp) or disk_assistant.is_sensitive_file(cp):
            continue
        norm_c = os.path.normcase(os.path.abspath(cp))
        if norm_c not in used_paths:
            used_paths.add(norm_c)
            return cand, None
    return None, f"Could not find a distinct matching file for '{raw}'."


def _extract_query_terms(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9\u0c00-\u0c7f]+", str(text or "").lower())
    seen: set[str] = set()
    out: list[str] = []
    for t in toks:
        if len(t) >= 2 and t not in _STOPWORDS and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:10]


def _extract_keyword_snippets(
    text: str,
    terms: list[str],
    *,
    budget_chars: int,
) -> tuple[str, list[str]]:
    """Return bounded excerpts prioritizing matching keyword hits and page headers."""
    clean = str(text or "").strip()
    if not clean:
        return "", []
    matched_terms: list[str] = []
    low = clean.lower()
    for t in terms:
        if t in low:
            matched_terms.append(t)

    if len(clean) <= budget_chars:
        return clean, matched_terms

    lines = clean.splitlines()
    picked_idx: set[int] = set()
    cur_page_hdr: dict[int, int] = {}
    last_pg = -1
    for i, ln in enumerate(lines):
        if re.match(r"^\[Page \d+\]$", ln.strip()):
            last_pg = i
        cur_page_hdr[i] = last_pg

    for i, ln in enumerate(lines):
        ll = ln.lower()
        if any(t in ll for t in terms):
            if cur_page_hdr[i] >= 0:
                picked_idx.add(cur_page_hdr[i])
            for j in range(max(0, i - 1), min(len(lines), i + 2)):
                picked_idx.add(j)

    parts: list[str] = []
    if picked_idx:
        prev_i = -2
        cur_len = 0
        for i in sorted(picked_idx):
            seg = lines[i]
            if i > prev_i + 1 and parts:
                parts.append("...")
                cur_len += 4
            if cur_len + len(seg) + 1 > budget_chars:
                break
            parts.append(seg)
            cur_len += len(seg) + 1
            prev_i = i
        # Top-up remaining space with document opening context if room left
        lead = "\n".join(lines[:min(12, len(lines))])
        if parts and cur_len + len(lead) + 30 < budget_chars and 0 not in picked_idx:
            parts = [lead, "..."] + parts
    else:
        parts = [clean[:budget_chars].rstrip()]

    joined = "\n".join(parts).strip()
    if len(joined) > budget_chars:
        joined = joined[:budget_chars].rstrip() + "..."
    return joined, matched_terms


def _compute_pair_diff(text_a: str, text_b: str, name_a: str, name_b: str) -> dict[str, Any]:
    """Compute clean line-level added/removed/modified summary between two extracted documents."""
    def _clean_lines(t: str) -> list[str]:
        out_l: list[str] = []
        seen_l: set[str] = set()
        for raw in str(t or "").splitlines():
            s = " ".join(raw.split()).strip()
            if not s or re.fullmatch(r"\[Page \d+\]", s):
                continue
            key = s.lower()
            if key not in seen_l:
                seen_l.add(key)
                out_l.append(s)
        return out_l

    la = _clean_lines(text_a)
    lb = _clean_lines(text_b)
    sm = difflib.SequenceMatcher(None, [x.lower() for x in la], [x.lower() for x in lb])

    removed: list[str] = []
    added: list[str] = []
    modified: list[tuple[str, str]] = []

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            blk_a = la[i1:i2]
            blk_b = lb[j1:j2]
            used_b: set[int] = set()
            for a_line in blk_a:
                best_j = -1
                best_r = 0.0
                for bj_idx, b_line in enumerate(blk_b):
                    if bj_idx in used_b:
                        continue
                    r = difflib.SequenceMatcher(None, a_line.lower(), b_line.lower()).ratio()
                    if r > best_r:
                        best_r = r
                        best_j = bj_idx
                if best_j >= 0 and best_r >= 0.56:
                    used_b.add(best_j)
                    modified.append((a_line, blk_b[best_j]))
                else:
                    removed.append(a_line)
            for bj_idx, b_line in enumerate(blk_b):
                if bj_idx not in used_b:
                    added.append(b_line)
        elif tag == "delete":
            removed.extend(la[i1:i2])
        elif tag == "insert":
            added.extend(lb[j1:j2])

    diff_lines: list[str] = []
    if modified:
        diff_lines.append(f"MODIFIED LINES ({name_a} -> {name_b}):")
        for old_l, new_l in modified[:18]:
            diff_lines.append(f"  - OLD: {old_l[:220]}")
            diff_lines.append(f"  + NEW: {new_l[:220]}")
    if removed:
        diff_lines.append(f"ONLY IN {name_a} (removed/missing in {name_b}):")
        for r_l in removed[:18]:
            diff_lines.append(f"  - {r_l[:220]}")
    if added:
        diff_lines.append(f"ONLY IN {name_b} (new/added vs {name_a}):")
        for a_l in added[:18]:
            diff_lines.append(f"  + {a_l[:220]}")
    if not diff_lines:
        diff_lines.append("Extracted text is identical across both files.")

    return {
        "added_count": len(added),
        "removed_count": len(removed),
        "modified_count": len(modified),
        "added": added[:18],
        "removed": removed[:18],
        "modified": modified[:18],
        "summary_block": "\n".join(diff_lines),
    }


def _call_gemini_text(
    *,
    system_text: str,
    user_text: str,
    gemini_keys: list[str],
    gemini_models: list[str],
    timeout: float = 9.0,
) -> tuple[str, str]:
    keys = [k for k in (gemini_keys or ()) if str(k).strip()]
    models = [m for m in (gemini_models or ()) if str(m).strip()] or ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
    if not keys:
        return "", ""

    body = json.dumps({
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 600},
    }).encode("utf-8")

    bad_keys: set[str] = set()
    for model in models:
        for api_key in keys[:3]:
            if api_key in bad_keys:
                continue
            url = f"{_GEMINI_API_BASE}/{model}:generateContent?key={api_key}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                cands = data.get("candidates") or []
                if cands:
                    parts = ((cands[0].get("content") or {}).get("parts")) or []
                    txt = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if txt:
                        return txt, model
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    bad_keys.add(api_key)
                continue
            except Exception:
                continue
    return "", ""


def _synthesize_answer(
    *,
    system_text: str,
    user_text: str,
    gemini_keys: list[str],
    gemini_models: list[str],
) -> tuple[str, str, str]:
    """Route synthesis through llm_router ('FOLDER_QA_PROVIDER') with Gemini/Groq failover."""
    mode, groq_keys = llm_router.route_config("FOLDER_QA_PROVIDER")
    if mode in ("groq", "auto") and groq_keys:
        txt_g, mod_g = llm_router.call_groq_chat(
            feature_key="FOLDER_QA_PROVIDER",
            system_text=system_text,
            user_text=user_text,
            vision=False,
            temperature=0.1,
            max_tokens=550,
            timeout=9.0,
            api_keys=groq_keys,
        )
        if txt_g:
            return txt_g, "groq", mod_g
        if mode == "groq":
            return "", "", ""

    txt_gm, mod_gm = _call_gemini_text(
        system_text=system_text,
        user_text=user_text,
        gemini_keys=gemini_keys,
        gemini_models=gemini_models,
        timeout=9.5,
    )
    if txt_gm:
        return txt_gm, "gemini", mod_gm

    if mode == "gemini" and not txt_gm:
        return "", "", ""
    return "", "", ""


def _build_offline_answer(
    *,
    eff_mode: str,
    docs: list[dict[str, Any]],
    pair_diff: dict[str, Any] | None,
    snippet_hits: list[dict[str, Any]],
) -> str:
    if eff_mode == "compare" and pair_diff is not None:
        a_nm, b_nm = docs[0]["name"], docs[1]["name"]
        if not pair_diff["added"] and not pair_diff["removed"] and not pair_diff["modified"]:
            return f"No text differences found between {a_nm} and {b_nm}."
        parts: list[str] = [f"Differences between {a_nm} and {b_nm}:"]
        if pair_diff["modified"]:
            parts.append("Changed: " + "; ".join(f"'{o[:80]}' -> '{n[:80]}'" for o, n in pair_diff["modified"][:3]))
        if pair_diff["added"]:
            parts.append(f"Added in {b_nm}: " + "; ".join(x[:80] for x in pair_diff["added"][:3]))
        if pair_diff["removed"]:
            parts.append(f"Removed from {a_nm}: " + "; ".join(x[:80] for x in pair_diff["removed"][:3]))
        return " ".join(parts)

    matched = [h for h in snippet_hits if h.get("matched_terms")]
    if matched:
        lines = [f"Found matches in {len(matched)} file(s):"]
        for h in matched[:5]:
            lines.append(f"- {h['name']} ({', '.join(h['matched_terms'])}): {h['snippet'][:180]}")
        return "\n".join(lines)
    return f"Checked {len(docs)} file(s) ({', '.join(d['name'] for d in docs)}), but could not connect to AI synthesis and no exact keyword matches stood out."


def answer_multi_doc(
    *,
    question: str = "",
    files: list[str] | None = None,
    query: str = "",
    file_type: str = "",
    folder: str = "",
    time_filter: str = "",
    mode: str = "auto",
    max_files: int = _DEFAULT_MAX_FILES,
    local_ocr_fn: Callable[[str], list[str]] | None = None,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    status_cb: Callable[[str], None] | None = None,
    cancel_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Compare 2+ files or answer a cross-document question across local files/folders."""
    t0 = time.perf_counter()
    q_clean = " ".join(str(question or "").strip().split())
    fn_filter = " ".join(str(query or "").strip().split())
    ft_clean = str(file_type or "").strip()
    fld_clean = str(folder or "").strip()
    tf_clean = str(time_filter or "").strip()
    req_mode = str(mode or "auto").strip().lower()
    cap_n = max(2, min(_MAX_FILES_CAP, int(max_files or _DEFAULT_MAX_FILES)))

    def _status(msg: str) -> None:
        if callable(status_cb):
            try:
                status_cb(msg)
            except Exception:
                pass

    if not q_clean:
        q_clean = "Compare these documents and summarize key differences or details." if (files and len(files) >= 2) else "Find relevant details across these files."

    used_paths: set[str] = set()
    targets: list[dict[str, Any]] = []
    explicit_files = [str(f).strip() for f in (files or ()) if str(f).strip()]

    if explicit_files:
        for item_q in explicit_files[:cap_n]:
            found_d, err_msg = _resolve_named_file(
                item_q,
                used_paths=used_paths,
                file_type=ft_clean,
                time_filter=tf_clean,
                folder=fld_clean,
            )
            if found_d is None:
                return {
                    "ok": False,
                    "opened": False,
                    "error": err_msg or f"Could not resolve '{item_q}'.",
                }
            targets.append(found_d)
    else:
        hits = disk_assistant.search_files(
            query=fn_filter,
            file_type=ft_clean,
            time_filter=tf_clean,
            folder=fld_clean,
            limit=cap_n,
        )
        # If user query topic ended up in `query` instead of `question`, fall back to scanning folder/file_type directly.
        if not hits and fn_filter and (ft_clean or fld_clean or tf_clean):
            hits = disk_assistant.search_files(
                query="",
                file_type=ft_clean,
                time_filter=tf_clean,
                folder=fld_clean,
                limit=cap_n,
            )
        for h in hits:
            hp = str(h.get("path") or "")
            if not hp or not os.path.isfile(hp) or disk_assistant.is_sensitive_file(hp):
                continue
            norm_h = os.path.normcase(os.path.abspath(hp))
            if norm_h not in used_paths:
                used_paths.add(norm_h)
                targets.append(h)
            if len(targets) >= cap_n:
                break

    if not targets:
        return {
            "ok": False,
            "opened": False,
            "error": "No matching non-sensitive files found on disk for that request.",
        }

    eff_mode = req_mode
    if eff_mode not in ("compare", "qa", "search"):
        if len(targets) == 2 and (explicit_files or re.search(r"\b(?:compar\w*|diff(?:erence)?s?|chang\w*|updat\w*|vs\.?|versus)\b", q_clean.lower())):
            eff_mode = "compare"
        else:
            eff_mode = "qa"

    if eff_mode == "compare" and len(targets) < 2:
        return {
            "ok": False,
            "opened": False,
            "error": f"Need at least 2 files to compare (only found '{targets[0]['name']}').",
        }

    _status(f"Reading {len(targets)} file(s) locally...")

    extracted_by_idx: dict[int, dict[str, Any]] = {}
    per_doc_max = 26000 if len(targets) <= 2 else max(8000, 32000 // len(targets))

    def _worker(idx_item: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        idx_v, meta = idx_item
        if callable(cancel_fn) and cancel_fn():
            return idx_v, {"ok": False, "path": meta["path"], "name": meta["name"], "error": "Cancelled."}
        res_ex = extract_document_text(
            str(meta["path"]),
            question=q_clean,
            max_chars=per_doc_max,
            local_ocr_fn=local_ocr_fn,
        )
        return idx_v, res_ex

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(targets))) as ex:
        for idx_v, doc_res in ex.map(_worker, list(enumerate(targets))):
            extracted_by_idx[idx_v] = doc_res

    if callable(cancel_fn) and cancel_fn():
        return {"ok": False, "opened": False, "cancelled": True, "error": "Cancelled."}

    docs = [extracted_by_idx[i] for i in range(len(targets)) if extracted_by_idx[i].get("ok") and extracted_by_idx[i].get("text")]
    failed_docs = [extracted_by_idx[i] for i in range(len(targets)) if not extracted_by_idx[i].get("ok") or not extracted_by_idx[i].get("text")]

    if not docs:
        errs = "; ".join(f"{d.get('name')}: {d.get('error', 'unreadable')}" for d in failed_docs[:3])
        return {"ok": False, "opened": False, "error": f"Could not extract text from matching files ({errs})."}
    if eff_mode == "compare" and len(docs) < 2:
        return {
            "ok": False,
            "opened": False,
            "error": f"Only 1 file could be read cleanly ({docs[0]['name']}); need 2 readable files to compare.",
        }

    terms = _extract_query_terms(q_clean)
    pair_diff: dict[str, Any] | None = None
    snippet_hits: list[dict[str, Any]] = []

    if eff_mode == "compare" and len(docs) == 2:
        pair_diff = _compute_pair_diff(docs[0]["text"], docs[1]["text"], docs[0]["name"], docs[1]["name"])
        _status(f"Comparing {docs[0]['name']} vs {docs[1]['name']}...")
        ex_budget = 6500
    else:
        _status(f"Checking {len(docs)} files for answer...")
        ex_budget = max(1400, min(5500, 20000 // len(docs)))

    doc_sections: list[str] = []
    matched_files: list[str] = []
    for idx_d, d in enumerate(docs, 1):
        snip, m_terms = _extract_keyword_snippets(d["text"], terms, budget_chars=ex_budget)
        if m_terms:
            matched_files.append(d["name"])
        snippet_hits.append({"name": d["name"], "matched_terms": m_terms, "snippet": snip})
        pg_info = f", {d['pages']} pages" if d.get("pages") else ""
        doc_sections.append(f"=== DOC {idx_d}: {d['name']} ({d['via']}{pg_info}) ===\n{snip}")

    if pair_diff is not None:
        user_prompt = (
            f"USER QUESTION: {q_clean}\n\n"
            f"LOCAL EXACT LINE DIFF ({docs[0]['name']} -> {docs[1]['name']}):\n{pair_diff['summary_block']}\n\n"
            + "\n\n".join(doc_sections)
        )
        system_prompt = (
            "You are Jarvis comparing local documents accurately without guessing. "
            "Highlight concrete additions, removals, updated numbers/dates/skills/bullets, or wording changes clearly in 2-5 concise sentences. "
            "Cite exact filenames when stating differences. Never fabricate changes not visible in the diff/excerpts."
        )
    else:
        user_prompt = (
            f"USER QUESTION: {q_clean}\n\n"
            f"SCANNED DOCUMENTS ({len(docs)} files):\n\n"
            + "\n\n".join(doc_sections)
        )
        system_prompt = (
            "You are Jarvis answering a cross-document question over multiple local files cleanly. "
            "Answer directly in 2-5 concise sentences citing EXACT filename(s) and page number(s) where each detail/date/ID appears. "
            "If nothing matches in these files, state clearly which files were checked."
        )

    ans_txt, prov_used, mod_used = _synthesize_answer(
        system_text=system_prompt,
        user_text=user_prompt,
        gemini_keys=list(gemini_keys or ()),
        gemini_models=list(gemini_models or ()),
    )
    if not ans_txt:
        ans_txt = _build_offline_answer(
            eff_mode=eff_mode,
            docs=docs,
            pair_diff=pair_diff,
            snippet_hits=snippet_hits,
        )
        prov_used = "local"
        mod_used = "offline_diff" if pair_diff is not None else "keyword_scan"

    out_payload: dict[str, Any] = {
        "ok": True,
        "opened": False,
        "mode": eff_mode,
        "answer": ans_txt,
        "provider": prov_used,
        "model": mod_used,
        "files_checked": [
            {
                "name": d["name"],
                "path": d["path"],
                "via": d["via"],
                "pages": d.get("pages"),
                "chars": len(d["text"]),
                "truncated": bool(d.get("truncated")),
            }
            for d in docs
        ],
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
    }
    if pair_diff is not None:
        out_payload["diff_stats"] = {
            "added": pair_diff["added_count"],
            "removed": pair_diff["removed_count"],
            "modified": pair_diff["modified_count"],
        }
    if matched_files:
        out_payload["matched_files"] = matched_files
    if failed_docs:
        out_payload["skipped_files"] = [{"name": d.get("name"), "error": d.get("error")} for d in failed_docs]
    return out_payload
