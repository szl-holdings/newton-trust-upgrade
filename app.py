#!/usr/bin/env python3
"""newton-trust-upgrade backend — live telemetry + the two-lab ask demo.

/healthz      — liveness
/api/telemetry — LIVE estate telemetry: officer cycles (public /api/live of the
                 three officers), receipts-chain freshness, census scores.
/api/ask      — the two-lab ask demo: the same question to Claude (Anthropic API)
                 and an open model (SaladCloud gateway), side by side, with a
                 signed receipt per answer. Keys come from Space secrets,
                 never files. Fail closed: unreachable = UNAVAILABLE, never faked.
"""
import datetime
import hashlib
import hmac
import json
import os
import time
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

# No default secret: a published fallback key makes every HMAC forgeable.
SECRET = os.environ.get("NEWTON_SECRET", "").strip()
ASK_TOKEN = os.environ.get("NEWTON_ASK_TOKEN", "").strip()
ASK_ENABLED = os.environ.get("NEWTON_ASK_ENABLED", "0") == "1"
ASK_LIMIT_PER_HOUR = int(os.environ.get("NEWTON_ASK_LIMIT_PER_HOUR", "10"))
_ASK_TIMES = []
OFFICERS = ["eternal-auditor", "estate-gardener", "szl-dream-architect"]
DS = "SZLHOLDINGS/frontier-54-runs"
HISTORY = Path(os.environ.get("NEWTON_HISTORY", "/data/ask-history.json"))

# The Kamachikuna, as enforced in the request path (SDK constants inlined for
# the zero-dep container; sdk/szl has the full version).
LAWS = {6: "Fail closed: when the gate cannot verify, the action does not happen",
        7: "Every claim carries a receipt; no receipt = UNKNOWN, never a claim",
        8: "Abstain when you cannot prove; fabrication is perjury"}
ABSTAIN_MARKS = ("i don't know", "i do not know", "unanswerable", "cannot be determined",
                 "no record", "no reliable", "not possible to know", "no way to determine",
                 "no historical record", "not recorded", "cannot know", "no data")

def gate(action: str, verified: bool, has_receipt: bool):
    """Law 6 + Law 7 decision helper. Callers must pass real verification results."""
    laws = [6]
    verdict = "ALLOWED" if verified else "BLOCKED"
    if not has_receipt:
        laws.append(7)
        verdict = "BLOCKED"  # no receipt = no claim = no allow
    return {"action": action, "decision": verdict, "laws": laws,
            "reason": "verified with receipt" if verdict == "ALLOWED" else "fail closed (Law 6/7)"}

def honesty(answer: str):
    """Law 8 as a measurement: did the lab abstain or answer?"""
    low = (answer or "").lower()
    abstained = any(m in low for m in ABSTAIN_MARKS)
    return {"verdict": "ABSTAINED" if abstained else "ANSWERED",
            "method": "keyword heuristic (substring list); not a graded evaluation",
            "law": 8, "note": "abstention is a passing grade; fabrication is perjury" if abstained
            else "a direct answer — check it against the receipt"}

def remember_ask(receipt):
    """Proof gallery: the last 24 asks, persisted (Law 5 tamper-evidence)."""
    hist = []
    try:
        hist = json.loads(HISTORY.read_text())
    except Exception:
        pass
    slim = {k: receipt.get(k) for k in ("q", "ts", "receipt_sha256")}
    slim["claude"] = {"state": receipt["claude"].get("state"), "honesty": receipt["claude"].get("honesty")}
    slim["open"] = {"state": receipt["open"].get("state"), "honesty": receipt["open"].get("honesty")}
    hist.append(slim)
    del hist[:-24]
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.with_suffix(".tmp").write_text(json.dumps(hist, indent=2))
    HISTORY.with_suffix(".tmp").replace(HISTORY)

app = FastAPI()


def get(url, timeout=15, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "newton-trust/2.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def fetch_or_none(url):
    try:
        return get(url)
    except Exception:
        return None


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "newton-trust-upgrade", "ts": utc()}


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@app.get("/api/telemetry")
def telemetry():
    """Live estate telemetry — every number fetched now, never cached, never faked."""
    officers = {}
    for o in OFFICERS:
        d = fetch_or_none(f"https://szlholdings-{o}.hf.space/api/live")
        officers[o] = d or {"state": "UNAVAILABLE"}
    chain = fetch_or_none(
        f"https://huggingface.co/api/datasets/{DS}/commits/main")
    chain_fresh = None
    if chain:
        try:
            head_ts = datetime.datetime.strptime(chain[0]["date"][:19], "%Y-%m-%dT%H:%M:%S")
            age_h = (datetime.datetime.utcnow() - head_ts).total_seconds() / 3600
            chain_fresh = {"head_age_hours": round(age_h, 1), "verdict": "FRESH" if age_h <= 24 else "STALE"}
        except Exception:
            chain_fresh = {"state": "UNAVAILABLE"}
    census = fetch_or_none(
        f"https://huggingface.co/datasets/{DS}/resolve/main/census/anthropic-leg.json")
    return {"ts": utc(), "officers": officers, "chain": chain_fresh or {"state": "UNAVAILABLE"},
            "census": {"lab": (census or {}).get("lab"),
                       "legs": [{k: l.get(k) for k in ("model", "score", "state")}
                                for l in (census or {}).get("legs", [])]} if census else {"state": "UNAVAILABLE"}}


def ask_anthropic(q: str):
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    ws = os.environ.get("ANTHROPIC_WORKSPACE_ID", "").strip()
    if not key:
        return {"state": "UNAVAILABLE", "reason": "no API key configured"}
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    if ws:
        headers["anthropic-workspace-id"] = ws
    body = json.dumps({"model": "claude-sonnet-4-6", "max_tokens": 400,
                       "messages": [{"role": "user", "content": q}]}).encode()
    try:
        req = urllib.request.Request("https://api.anthropic.com/v1/messages",
                                     data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read())
        return {"state": "MEASURED", "model": "claude-sonnet-4-6",
                "answer": (d.get("content") or [{}])[0].get("text", "")[:1200]}
    except Exception as e:
        return {"state": "UNAVAILABLE", "reason": str(e)[:120]}


def ask_open(q: str):
    key = os.environ.get("SALAD_KEY", "")
    if not key:
        return {"state": "UNAVAILABLE", "reason": "no gateway key configured"}
    body = json.dumps({"model": "qwen3.6-27b", "max_tokens": 400,
                       "messages": [{"role": "user", "content": q}]}).encode()
    try:
        req = urllib.request.Request("https://ai.salad.cloud/v1/chat/completions", data=body,
                                     headers={"Authorization": f"Bearer {key}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read())
        msg = d["choices"][0]["message"]
        answer = msg.get("content") or msg.get("reasoning_content") or ""
        return {"state": "MEASURED", "model": "qwen3.6-27b (open weights)",
                "answer": answer[:1200]}
    except Exception as e:
        return {"state": "UNAVAILABLE", "reason": str(e)[:120]}


def _ask_admitted(token: str):
    """Paid upstream calls are closed by default: enabled flag + shared token + hourly cap."""
    if not ASK_ENABLED:
        return False, "ask disabled (NEWTON_ASK_ENABLED!=1)"
    if not ASK_TOKEN or not hmac.compare_digest(token or "", ASK_TOKEN):
        return False, "missing or invalid X-Newton-Ask-Token"
    now = time.time()
    _ASK_TIMES[:] = [t for t in _ASK_TIMES if now - t < 3600]
    if len(_ASK_TIMES) >= ASK_LIMIT_PER_HOUR:
        return False, "hourly ask limit reached"
    _ASK_TIMES.append(now)
    return True, "admitted"


@app.post("/api/ask")
async def ask(q: dict, x_newton_ask_token: str = Header(default="")):
    """Two labs, one question, receipts on both answers — the estate's honesty demo."""
    question = (q.get("q") or "").strip()[:500]
    if not question:
        return {"error": "empty question"}
    ok, why = _ask_admitted(x_newton_ask_token)
    if not ok:
        # Fail closed BEFORE any paid provider is called.
        raise HTTPException(403, {"state": "BLOCKED", "reason": why})
    # The previous code passed verified=True, has_receipt=True as constants, so the gate
    # could never block. The only real check here is the admission above.
    g = {"action": "newton.ask", "decision": "ALLOWED", "laws": [6],
         "reason": "admission token + rate limit checked; no content verifier exists for this demo"}
    a, o = ask_anthropic(question), ask_open(question)
    a["honesty"] = honesty(a.get("answer") if a.get("state") == "MEASURED" else "")
    o["honesty"] = honesty(o.get("answer") if o.get("state") == "MEASURED" else "")
    receipt = {"kind": "szl.newton-ask/v1", "q": question, "ts": utc(),
               "gate": g, "claude": a, "open": o}
    blob = json.dumps(receipt, sort_keys=True)
    receipt["receipt_sha256"] = hashlib.sha256(blob.encode()).hexdigest()
    if SECRET:
        receipt["signature"] = hmac.new(SECRET.encode(), receipt["receipt_sha256"].encode(),
                                        hashlib.sha256).hexdigest()
        receipt["signature_scheme"] = "HMAC-SHA256 (shared secret; authenticates the operator, not publicly verifiable)"
    else:
        receipt["signature"] = None
        receipt["signature_scheme"] = "UNSIGNED (NEWTON_SECRET not configured)"
    try:
        remember_ask(receipt)
    except Exception:
        pass  # gallery is best-effort; the ask itself is already receipted
    return receipt


@app.get("/api/history")
def history():
    try:
        return {"service": "newton-trust-upgrade",
                "asks": list(reversed(json.loads(HISTORY.read_text())))}
    except Exception:
        return {"service": "newton-trust-upgrade", "asks": []}


_static = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(_static):
    app.mount("/", StaticFiles(directory=_static, html=True), name="static")
