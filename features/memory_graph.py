"""Local persistent Personal Memory Graph indexed with 256-dim Gemini embeddings."""

from __future__ import annotations

from datetime import date, datetime
import json
import math
import os
import pathlib
import re
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request
import uuid

import jarvis_config
import llm_router

_DEFAULT_DIMS = 256
_MAX_MEMORIES = 2000

_STORE_LOCK = threading.RLock()
_MEM_CACHE: dict[str, dict[str, Any]] = {}
_EMBED_COOLDOWN_UNTIL: float = 0.0

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does",
    "for", "from", "had", "has", "have", "he", "her", "his", "how", "i",
    "in", "is", "it", "its", "me", "my", "of", "on", "or", "she", "that",
    "the", "their", "them", "they", "this", "to", "was", "were", "what",
    "when", "where", "which", "who", "whose", "will", "with", "you", "your",
})

_SECRET_PHRASE_RE = re.compile(
    r"\b(?:my\s+)?(?:password|passcode|pin\s*(?:code|number)?|cvv|otp|one[\s-]*time\s*password|"
    r"secret\s*key|private\s*key|api\s*key|atm\s*pin|mpin|tpin)\s*(?:is|=|:)\s*\S+",
    re.IGNORECASE,
)
_SECRET_TOKEN_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|gsk_[0-9A-Za-z]{16,}|sk-[0-9A-Za-z\-_]{20,}|"
    r"gh[pousr]_[0-9A-Za-z]{20,}|-----BEGIN\s+[A-Z\s]*PRIVATE\s+KEY-----)",
)

_OWES_RE = re.compile(r"\b(?:owes?|owed|lent|loan|borrow(?:ed)?|pay\s+(?:\w+\s+)?back|due\s+to\s+me|receivable)\b", re.IGNORECASE)
_AMOUNT_RE = re.compile(r"(?:₹|rs\.?\s*|inr\s*|\$)\s*\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s*(?:rupees|rs|inr|dollars)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_DAY_RE = re.compile(
    r"\b(" + "|".join(_MONTH_MAP.keys()) + r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(20\d{2}))?\b",
    re.IGNORECASE,
)


def get_memory_path(custom_path: pathlib.Path | str | None = None) -> pathlib.Path:
    """Return persistent local memory graph path (%APPDATA%\\Jarvis-Beta\\memory.json)."""
    if custom_path:
        return pathlib.Path(custom_path)
    return jarvis_config.get_user_config_dir() / "memory.json"


def _is_blocked_secret(text: str) -> bool:
    """Block saving passwords, OTPs, PINs, CVVs, private keys, or API tokens into plain JSON."""
    s = str(text or "").strip()
    if not s:
        return False
    return bool(_SECRET_PHRASE_RE.search(s) or _SECRET_TOKEN_RE.search(s))


def _tokenize(text: str, *, drop_stop: bool = True) -> set[str]:
    toks = [t.lower() for t in _TOKEN_RE.findall(str(text or ""))]
    if drop_stop:
        toks = [t for t in toks if t not in _STOPWORDS and len(t) > 1]
    return set(toks)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [round(v / norm, 6) for v in vec]


def _cosine_dot(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


def _get_embedding_model() -> str:
    return jarvis_config.get_env_setting("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip() or "gemini-embedding-001"


def _embed_texts(
    texts: list[str],
    *,
    task_type: str,
    gemini_keys: list[str] | None = None,
    dims: int = _DEFAULT_DIMS,
    timeout: float = 3.5,
) -> list[list[float]] | None:
    """Generate L2-normalized 256-dim Gemini embeddings via batchEmbedContents / embedContent."""
    global _EMBED_COOLDOWN_UNTIL
    clean_texts = [str(t or "").strip() for t in texts]
    if not clean_texts:
        return []
    if time.monotonic() < _EMBED_COOLDOWN_UNTIL:
        return None
    keys = [k for k in (gemini_keys or jarvis_config.load_gemini_keys()) if k]
    if not keys:
        return None

    model = _get_embedding_model()
    is_v2 = "embedding-2" in model.lower()
    prefix = "retrieval_query | query:" if "QUERY" in task_type else "retrieval_document | content:"

    for api_key in keys[:2]:
        try:
            if len(clean_texts) == 1:
                rendered = f"task: {prefix} {clean_texts[0]}" if is_v2 else clean_texts[0]
                payload: dict[str, Any] = {
                    "model": f"models/{model}",
                    "content": {"parts": [{"text": rendered}]},
                    "outputDimensionality": int(dims),
                }
                if not is_v2:
                    payload["taskType"] = task_type
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent?key={api_key}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                vals = ((data.get("embedding") or {}).get("values")) or []
                if len(vals) == dims:
                    return [_l2_normalize([float(x) for x in vals])]
            else:
                reqs = []
                for txt in clean_texts:
                    rendered = f"task: {prefix} {txt}" if is_v2 else txt
                    item: dict[str, Any] = {
                        "model": f"models/{model}",
                        "content": {"parts": [{"text": rendered}]},
                        "outputDimensionality": int(dims),
                    }
                    if not is_v2:
                        item["taskType"] = task_type
                    reqs.append(item)
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents?key={api_key}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps({"requests": reqs}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                embs = data.get("embeddings") or []
                if len(embs) == len(clean_texts) and all(len(e.get("values") or []) == dims for e in embs):
                    return [_l2_normalize([float(x) for x in (e.get("values") or [])]) for e in embs]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                continue
            if e.code in (404, 429):
                _EMBED_COOLDOWN_UNTIL = time.monotonic() + 60.0
                return None
        except Exception:
            _EMBED_COOLDOWN_UNTIL = time.monotonic() + 15.0
            return None
    return None


def _file_sig(mpath: pathlib.Path) -> tuple[int, int]:
    try:
        st = mpath.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


def _load_store(mpath: pathlib.Path) -> dict[str, Any]:
    key = str(mpath.resolve())
    sig = _file_sig(mpath)
    with _STORE_LOCK:
        cached = _MEM_CACHE.get(key)
        if cached is not None and cached.get("_sig") == sig:
            return cached["data"]
        store: dict[str, Any] = {"schema_version": 1, "dims": _DEFAULT_DIMS, "items": []}
        if mpath.exists():
            try:
                raw = json.loads(mpath.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("items"), list):
                    store = raw
                    store.setdefault("schema_version", 1)
                    store.setdefault("dims", _DEFAULT_DIMS)
            except Exception:
                pass
        _MEM_CACHE[key] = {"_sig": sig, "data": store}
        return store


def _save_store(mpath: pathlib.Path, store: dict[str, Any]) -> None:
    key = str(mpath.resolve())
    with _STORE_LOCK:
        items = list(store.get("items") or [])[-_MAX_MEMORIES:]
        store["items"] = items
        mpath.parent.mkdir(parents=True, exist_ok=True)
        tmp = mpath.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, mpath)
        _MEM_CACHE[key] = {"_sig": _file_sig(mpath), "data": store}


def _infer_due_date(text: str, today: date | None = None) -> str | None:
    ref = today or date.today()
    m_iso = _ISO_DATE_RE.search(text)
    if m_iso:
        return m_iso.group(1)
    m_md = _MONTH_DAY_RE.search(text)
    if m_md:
        mon = _MONTH_MAP[m_md.group(1).lower()]
        day = int(m_md.group(2))
        yr = int(m_md.group(3)) if m_md.group(3) else ref.year
        try:
            cand = date(yr, mon, day)
            if not m_md.group(3) and cand < ref and any(k in text.lower() for k in ("renew", "due", "expiry", "expire", "next")):
                cand = date(ref.year + 1, mon, day)
            return cand.isoformat()
        except ValueError:
            return None
    return None


def _heuristic_extract_facts(raw_text: str) -> list[dict[str, Any]]:
    """Split natural text into structured memory items cleanly when offline or LLM-skipped."""
    txt = " ".join(str(raw_text or "").strip().split())
    txt = re.sub(r"^(?:remember(?:\s+that)?|note(?:\s+that)?|save(?:\s+that)?|keep\s+in\s+mind)\s*[:,-]?\s*", "", txt, flags=re.IGNORECASE).strip()
    if not txt:
        return []

    clauses = [c.strip(" .;") for c in re.split(r"\s*(?:;|,\s*and\s+|\band\s+(?=[A-Z0-9])|,\s+(?=(?:my|[A-Z][a-z]+(?:'s|\s+(?:owes?|renews?|is|are|due)))))\s*", txt) if c.strip(" .;")]
    if len(clauses) <= 1:
        clauses = [txt]

    out: list[dict[str, Any]] = []
    for cl in clauses:
        amt_m = _AMOUNT_RE.search(cl)
        due = _infer_due_date(cl)
        cat = "finance" if (_OWES_RE.search(cl) or amt_m) else ("schedule" if due else "personal")
        rel = "owes_user" if _OWES_RE.search(cl) else ("renewal_date" if "renew" in cl.lower() or "expir" in cl.lower() else "fact")
        if "upi" in cl.lower():
            rel = "upi_id"
        elif "roll number" in cl.lower():
            rel = "roll_number"

        subj_m = re.match(r"^(?:my\s+)?([A-Za-z][A-Za-z0-9\s]{1,32}?)(?:'s|\s+(?:owes?|renews?|expires?|is|are|due))\b", cl, re.IGNORECASE)
        subject = subj_m.group(1).strip().title() if subj_m else "General"
        ents = sorted(_tokenize(cl))[:8]
        out.append({
            "subject": subject,
            "relation": rel,
            "category": cat,
            "fact": cl,
            "entities": ents,
            "due_date": due,
            "amount": amt_m.group(0).strip() if amt_m else None,
        })
    return out


def _call_gemini_extract(
    *,
    system_text: str,
    user_text: str,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    timeout: float = 5.5,
) -> str:
    keys = [k for k in (gemini_keys or jarvis_config.load_gemini_keys()) if k]
    models = [m for m in (gemini_models or [jarvis_config.get_env_setting("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite"), jarvis_config.get_env_setting("DESKTOP_PLANNER_MODEL", "gemini-3.5-flash")]) if m]
    if not keys or not models:
        return ""
    body = json.dumps({
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 600, "responseMimeType": "application/json"},
    }).encode("utf-8")
    for model_name in list(dict.fromkeys(models)):
        for api_key in keys[:2]:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                c_parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                txt = "".join(str(p.get("text") or "") for p in c_parts).strip()
                if txt:
                    return txt
            except Exception:
                continue
    return ""


def _extract_structured_facts(
    raw_text: str,
    *,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Use configured fast provider (MEMORY_GRAPH_PROVIDER) to split and structure personal facts."""
    today_s = date.today().isoformat()
    sys_msg = (
        f"Extract standalone factual memories from the user statement into strict JSON. Today is {today_s}.\n"
        "Return ONLY JSON: {\"facts\": [{\"subject\": \"...\", \"relation\": \"snake_case_label\", "
        "\"category\": \"finance|schedule|contact|id|preference|personal\", "
        "\"fact\": \"clean concise self-contained fact\", \"entities\": [\"lowercase\", \"tags\"], "
        "\"due_date\": \"YYYY-MM-DD or null\", \"amount\": \"string or null\"}]}.\n"
        "Split unrelated items in one sentence into separate fact entries cleanly. Preserve exact names, IDs, and numbers."
    )
    usr_msg = f"Statement:\n{raw_text}"
    mode, groq_keys = llm_router.route_config("MEMORY_GRAPH_PROVIDER")

    raw_json = ""
    if mode in ("groq", "auto") and groq_keys:
        raw_json, _ = llm_router.call_groq_chat(
            feature_key="MEMORY_GRAPH_PROVIDER",
            system_text=sys_msg,
            user_text=usr_msg,
            vision=False,
            temperature=0.0,
            max_tokens=520,
            timeout=4.5,
            api_keys=groq_keys,
        )
    if not raw_json and mode != "groq":
        raw_json = _call_gemini_extract(
            system_text=sys_msg,
            user_text=usr_msg,
            gemini_keys=gemini_keys,
            gemini_models=gemini_models,
        )

    parsed = llm_router.extract_json_dict(raw_json) if raw_json else None
    facts = parsed.get("facts") if isinstance(parsed, dict) else None
    if isinstance(facts, list) and facts:
        cleaned: list[dict[str, Any]] = []
        for f in facts:
            if not isinstance(f, dict):
                continue
            fact_txt = str(f.get("fact") or "").strip()
            if not fact_txt:
                continue
            subj = str(f.get("subject") or "General").strip() or "General"
            rel = re.sub(r"[^a-z0-9_]+", "_", str(f.get("relation") or "fact").strip().lower()).strip("_") or "fact"
            cat = str(f.get("category") or "personal").strip().lower() or "personal"
            ents = [str(e).strip().lower() for e in (f.get("entities") or []) if str(e).strip()]
            if not ents:
                ents = sorted(_tokenize(f"{subj} {fact_txt}"))[:8]
            due_v = str(f.get("due_date") or "").strip()
            due = due_v if _ISO_DATE_RE.fullmatch(due_v) else _infer_due_date(fact_txt)
            amt_v = str(f.get("amount") or "").strip()
            amt = amt_v if amt_v and amt_v.lower() != "null" else None
            cleaned.append({
                "subject": subj,
                "relation": rel,
                "category": cat,
                "fact": fact_txt,
                "entities": ents,
                "due_date": due,
                "amount": amt,
            })
        if cleaned:
            return cleaned
    return _heuristic_extract_facts(raw_text)


def _embed_text_representation(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("subject") or ""),
        str(item.get("relation") or "").replace("_", " "),
        str(item.get("fact") or ""),
        " ".join(str(e) for e in (item.get("entities") or [])),
    ]
    if item.get("due_date"):
        parts.append(f"date {item['due_date']}")
    if item.get("amount"):
        parts.append(f"amount {item['amount']}")
    return " | ".join(p.strip() for p in parts if p.strip())


def _backfill_missing_embeddings(
    store: dict[str, Any],
    *,
    gemini_keys: list[str] | None = None,
) -> bool:
    """Lazily compute 256-dim embeddings for any stored nodes missing up-to-date vectors."""
    cur_model = _get_embedding_model()
    missing_idx: list[int] = []
    texts: list[str] = []
    items = store.get("items") or []
    for idx, it in enumerate(items):
        if str(it.get("status") or "active") == "archived":
            continue
        vec = it.get("vec")
        if (not isinstance(vec, list)) or (len(vec) != _DEFAULT_DIMS) or (it.get("embed_model") != cur_model):
            missing_idx.append(idx)
            texts.append(_embed_text_representation(it))
    if not missing_idx:
        return False

    vecs = _embed_texts(texts[:64], task_type="RETRIEVAL_DOCUMENT", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS)
    if not vecs:
        return False
    for idx, vec in zip(missing_idx[: len(vecs)], vecs):
        items[idx]["vec"] = vec
        items[idx]["embed_model"] = cur_model
    return True


def _score_item(item: dict[str, Any], query: str, q_vec: list[float] | None) -> float:
    q_low = str(query or "").strip().lower()
    q_toks = _tokenize(query)
    hay_parts = [
        str(item.get("subject") or ""),
        str(item.get("relation") or "").replace("_", " "),
        str(item.get("category") or ""),
        str(item.get("fact") or ""),
        " ".join(str(e) for e in (item.get("entities") or [])),
    ]
    hay = " ".join(hay_parts).lower()
    i_toks = _tokenize(hay)

    lex = 0.0
    if q_toks:
        hits = len(q_toks & i_toks)
        lex = hits / max(1, len(q_toks))
        subj_low = str(item.get("subject") or "").strip().lower()
        if subj_low and subj_low != "general" and subj_low in q_low:
            lex = min(1.0, lex + 0.35)

    # Structural graph hints (finance/owes & upcoming due dates).
    bonus = 0.0
    if _OWES_RE.search(q_low) and (item.get("relation") in ("owes_user", "user_owes") or item.get("category") == "finance"):
        bonus += 0.28
    if any(k in q_low for k in ("due", "renew", "expir", "deadline", "upcoming")) and item.get("due_date"):
        bonus += 0.22

    cos = 0.0
    vec = item.get("vec")
    if q_vec and isinstance(vec, list) and len(vec) == len(q_vec):
        cos = max(0.0, _cosine_dot(q_vec, vec))
        return round(0.60 * cos + 0.35 * lex + bonus, 4)
    return round(lex + bonus, 4)


def _public_item(item: dict[str, Any], score: float | None = None) -> dict[str, Any]:
    out = {
        "id": item.get("id"),
        "subject": item.get("subject"),
        "relation": item.get("relation"),
        "category": item.get("category"),
        "fact": item.get("fact"),
        "entities": list(item.get("entities") or []),
        "due_date": item.get("due_date"),
        "amount": item.get("amount"),
        "status": item.get("status", "active"),
        "updated_at": item.get("updated_at"),
    }
    if score is not None:
        out["score"] = score
    return out


def save_memories(
    text: str,
    *,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Parse and persist one or more explicit memories with 256-dim embeddings."""
    raw = str(text or "").strip()
    if not raw:
        return {"ok": False, "error": "Tell me what you want me to remember."}
    if _is_blocked_secret(raw):
        return {
            "ok": False,
            "error": "For security, Jarvis refuses to store passwords, OTPs, PINs, CVVs, private keys, or API tokens in memory.",
        }

    facts = _extract_structured_facts(raw, gemini_keys=gemini_keys, gemini_models=gemini_models)
    if not facts:
        return {"ok": False, "error": "Could not extract a clear fact to remember."}

    for f in facts:
        if _is_blocked_secret(str(f.get("fact") or "")):
            return {
                "ok": False,
                "error": "For security, Jarvis refuses to store passwords, OTPs, PINs, CVVs, or API keys in memory.",
            }

    embed_inputs = [_embed_text_representation(f) for f in facts]
    vecs = _embed_texts(embed_inputs, task_type="RETRIEVAL_DOCUMENT", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS)
    cur_model = _get_embedding_model()
    now_iso = datetime.now().isoformat(timespec="seconds")
    mpath = get_memory_path(memory_path)

    with _STORE_LOCK:
        store = _load_store(mpath)
        items: list[dict[str, Any]] = list(store.get("items") or [])
        saved_nodes: list[dict[str, Any]] = []
        superseded_count = 0

        for idx, f in enumerate(facts):
            fact_norm = " ".join(f["fact"].lower().split())
            subj_low = f["subject"].lower()
            rel_low = f["relation"].lower()
            dup = next(
                (
                    it for it in items
                    if it.get("status", "active") == "active"
                    and " ".join(str(it.get("fact") or "").lower().split()) == fact_norm
                ),
                None,
            )
            if dup is not None:
                saved_nodes.append(_public_item(dup))
                continue

            # Supersede older active node for single-valued attributes (same subject + specific relation).
            if subj_low != "general" and rel_low not in ("fact", "owes_user", "user_owes"):
                for prev in items:
                    if (
                        prev.get("status", "active") == "active"
                        and str(prev.get("subject") or "").lower() == subj_low
                        and str(prev.get("relation") or "").lower() == rel_low
                    ):
                        prev["status"] = "archived"
                        prev["updated_at"] = now_iso
                        superseded_count += 1

            vec = vecs[idx] if (vecs and idx < len(vecs)) else []
            node = {
                "id": f"mem_{uuid.uuid4().hex[:8]}",
                "subject": f["subject"],
                "relation": f["relation"],
                "category": f["category"],
                "fact": f["fact"],
                "entities": list(f.get("entities") or []),
                "due_date": f.get("due_date"),
                "amount": f.get("amount"),
                "status": "active",
                "created_at": now_iso,
                "updated_at": now_iso,
                "embed_model": cur_model if vec else "",
                "vec": vec,
            }
            items.append(node)
            saved_nodes.append(_public_item(node))

        store["items"] = items
        _save_store(mpath, store)

    return {
        "ok": True,
        "action": "save",
        "saved_count": len(saved_nodes),
        "superseded_count": superseded_count,
        "embedded": bool(vecs),
        "memories": saved_nodes,
        "memory_path": str(mpath),
    }


def recall_memories(
    query: str,
    *,
    limit: int = 5,
    include_settled: bool = False,
    gemini_keys: list[str] | None = None,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Recall matching memories using 256-dim Gemini cosine similarity + entity/lexical matching."""
    q = str(query or "").strip()
    if not q:
        return list_memories(memory_path=memory_path, limit=limit)

    mpath = get_memory_path(memory_path)
    with _STORE_LOCK:
        store = _load_store(mpath)
        items = list(store.get("items") or [])
        if not items:
            return {"ok": True, "action": "recall", "query": q, "matches": [], "count": 0, "note": "No saved memories yet."}
        if _backfill_missing_embeddings(store, gemini_keys=gemini_keys):
            _save_store(mpath, store)

        q_vecs = _embed_texts([q], task_type="RETRIEVAL_QUERY", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS, timeout=3.0)
        q_vec = q_vecs[0] if q_vecs else None

        allowed_statuses = {"active", "settled"} if include_settled else {"active"}
        scored: list[tuple[float, dict[str, Any]]] = []
        for it in items:
            if str(it.get("status") or "active") not in allowed_statuses:
                continue
            sc = _score_item(it, q, q_vec)
            scored.append((sc, it))

    scored.sort(key=lambda pair: str(pair[1].get("updated_at") or ""), reverse=True)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    min_thresh = 0.24 if q_vec else 0.12
    hits = [_public_item(it, score=sc) for sc, it in scored if sc >= min_thresh][: max(1, min(15, int(limit or 5)))]

    return {
        "ok": True,
        "action": "recall",
        "query": q,
        "used_embeddings": bool(q_vec),
        "count": len(hits),
        "matches": hits,
    }


def update_memory(
    query: str,
    *,
    new_text: str = "",
    status: str = "",
    memory_id: str = "",
    gemini_keys: list[str] | None = None,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Update a matching active memory (e.g. partial payment or mark 'settled')."""
    if _is_blocked_secret(new_text):
        return {
            "ok": False,
            "error": "For security, Jarvis refuses to store passwords, OTPs, PINs, CVVs, or API keys in memory.",
        }

    mpath = get_memory_path(memory_path)
    mid = str(memory_id or "").strip()
    new_stat = str(status or "").strip().lower()
    if new_stat in ("paid", "done", "completed", "resolved", "closed"):
        new_stat = "settled"

    with _STORE_LOCK:
        store = _load_store(mpath)
        items = list(store.get("items") or [])
        target_idx: int | None = None
        if mid:
            for idx, it in enumerate(items):
                if it.get("id") == mid:
                    target_idx = idx
                    break
        elif str(query or "").strip():
            q_vecs = _embed_texts([query], task_type="RETRIEVAL_QUERY", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS, timeout=2.5)
            q_vec = q_vecs[0] if q_vecs else None
            best_sc = 0.0
            for idx, it in enumerate(items):
                if str(it.get("status") or "active") != "active":
                    continue
                sc = _score_item(it, query, q_vec)
                if sc > best_sc:
                    best_sc = sc
                    target_idx = idx
            if best_sc < (0.24 if q_vec else 0.12):
                target_idx = None

        if target_idx is None:
            return {"ok": False, "error": f"No active memory matched '{query or mid}'."}

        node = dict(items[target_idx])
        now_iso = datetime.now().isoformat(timespec="seconds")
        if str(new_text or "").strip():
            node["fact"] = str(new_text).strip()
            amt_m = _AMOUNT_RE.search(node["fact"])
            node["amount"] = amt_m.group(0).strip() if amt_m else node.get("amount")
            due = _infer_due_date(node["fact"])
            if due:
                node["due_date"] = due
            node["entities"] = sorted(_tokenize(f"{node.get('subject', '')} {node['fact']}"))[:8]
            new_vecs = _embed_texts([_embed_text_representation(node)], task_type="RETRIEVAL_DOCUMENT", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS)
            if new_vecs:
                node["vec"] = new_vecs[0]
                node["embed_model"] = _get_embedding_model()
        if new_stat in ("active", "settled", "archived"):
            node["status"] = new_stat
        node["updated_at"] = now_iso
        items[target_idx] = node
        store["items"] = items
        _save_store(mpath, store)

    return {"ok": True, "action": "update", "memory": _public_item(node)}


def forget_memory(
    query: str = "",
    *,
    memory_id: str = "",
    clear_all: bool = False,
    confirm: bool = False,
    gemini_keys: list[str] | None = None,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Delete a matching saved memory (or all memories with explicit confirm=True)."""
    mpath = get_memory_path(memory_path)
    with _STORE_LOCK:
        store = _load_store(mpath)
        items = list(store.get("items") or [])
        if clear_all:
            if not confirm:
                return {"ok": False, "needs_confirmation": True, "count": len(items), "error": "Confirm before clearing all saved memories."}
            removed = len(items)
            store["items"] = []
            _save_store(mpath, store)
            return {"ok": True, "action": "forget", "removed_count": removed}

        mid = str(memory_id or "").strip()
        if mid:
            kept = [it for it in items if it.get("id") != mid]
            if len(kept) == len(items):
                return {"ok": False, "error": f"Memory '{mid}' not found."}
            store["items"] = kept
            _save_store(mpath, store)
            return {"ok": True, "action": "forget", "removed_count": 1, "id": mid}

        q = str(query or "").strip()
        if not q:
            return {"ok": False, "error": "Specify which memory to forget."}
        q_vecs = _embed_texts([q], task_type="RETRIEVAL_QUERY", gemini_keys=gemini_keys, dims=_DEFAULT_DIMS, timeout=2.5)
        q_vec = q_vecs[0] if q_vecs else None
        best_idx = None
        best_sc = 0.0
        for idx, it in enumerate(items):
            if str(it.get("status") or "active") == "archived":
                continue
            sc = _score_item(it, q, q_vec)
            if sc > best_sc:
                best_sc = sc
                best_idx = idx
        if best_idx is None or best_sc < (0.24 if q_vec else 0.15):
            return {"ok": False, "error": f"No saved memory matched '{q}'."}
        removed_node = _public_item(items.pop(best_idx))
        store["items"] = items
        _save_store(mpath, store)
    return {"ok": True, "action": "forget", "removed_count": 1, "removed": removed_node}


def list_memories(
    *,
    category: str = "",
    subject: str = "",
    include_settled: bool = False,
    upcoming_days: int | None = None,
    limit: int = 20,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """List saved memories filtered optionally by category, subject, or upcoming due_date window."""
    mpath = get_memory_path(memory_path)
    cat_f = str(category or "").strip().lower()
    sub_f = str(subject or "").strip().lower()
    today_d = date.today()

    with _STORE_LOCK:
        store = _load_store(mpath)
        items = list(store.get("items") or [])

    allowed = {"active", "settled"} if include_settled else {"active"}
    out: list[dict[str, Any]] = []
    for it in reversed(items):
        if str(it.get("status") or "active") not in allowed:
            continue
        if cat_f and str(it.get("category") or "").lower() != cat_f:
            continue
        if sub_f and sub_f not in str(it.get("subject") or "").lower() and sub_f not in str(it.get("fact") or "").lower():
            continue
        if upcoming_days is not None:
            due_s = str(it.get("due_date") or "").strip()
            if not due_s:
                continue
            try:
                delta = (date.fromisoformat(due_s) - today_d).days
            except ValueError:
                continue
            if delta < -1 or delta > int(upcoming_days):
                continue
        out.append(_public_item(it))
        if len(out) >= max(1, int(limit or 20)):
            break

    return {"ok": True, "action": "list", "count": len(out), "memories": out, "memory_path": str(mpath)}


def run_memory_vault(
    args: dict[str, Any],
    *,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    status_cb: Callable[[str], None] | None = None,
    memory_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Unified tool handler for memory_vault(action='save'|'recall'|'update'|'forget'|'list')."""
    act = str(args.get("action") or "").strip().lower()
    text = str(args.get("text") or args.get("fact") or "").strip()
    query = str(args.get("query") or "").strip()
    if not act:
        act = "save" if text and not query else "recall"

    if act == "save":
        if callable(status_cb):
            status_cb("Saving to personal memory...")
        return save_memories(text or query, gemini_keys=gemini_keys, gemini_models=gemini_models, memory_path=memory_path)
    if act == "recall":
        return recall_memories(
            query or text,
            limit=int(args.get("limit") or 5),
            include_settled=bool(args.get("include_settled", False)),
            gemini_keys=gemini_keys,
            memory_path=memory_path,
        )
    if act == "update":
        if callable(status_cb):
            status_cb("Updating memory...")
        return update_memory(
            query or str(args.get("subject") or ""),
            new_text=text,
            status=str(args.get("status") or ""),
            memory_id=str(args.get("memory_id") or ""),
            gemini_keys=gemini_keys,
            memory_path=memory_path,
        )
    if act == "forget":
        return forget_memory(
            query or text,
            memory_id=str(args.get("memory_id") or ""),
            clear_all=bool(args.get("clear_all", False)),
            confirm=bool(args.get("confirm", False)),
            gemini_keys=gemini_keys,
            memory_path=memory_path,
        )
    if act == "list":
        up = args.get("upcoming_days")
        return list_memories(
            category=str(args.get("category") or ""),
            subject=str(args.get("subject") or ""),
            include_settled=bool(args.get("include_settled", False)),
            upcoming_days=int(up) if up is not None else None,
            limit=int(args.get("limit") or 20),
            memory_path=memory_path,
        )
    return {"ok": False, "error": f"Unknown memory_vault action '{act}'. Use: save, recall, update, forget, or list."}
