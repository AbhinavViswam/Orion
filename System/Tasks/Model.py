"""
One round of a tool-calling model (port of Mark LVII's core/tasks/brain.py).

The engine drives the loop; this answers one question: given the conversation so far and the tools on offer,
what does the model say or call next?

It walks the same Gemini ladder and cooldowns as Brain/Gemini.py, with one difference. Gemini.call() leads
with a Live rung and its provider path passes no tools: right for one-shot calls, wrong here, where a turn
landing on either would come back as prose describing a call. So this uses the ladder's REST models, and
makes the configured side-call provider a real tool-calling rung. The laptop's own brain is never a rung:
a background task reads the web, and the on-device mode means "nothing to a cloud AI", so in that mode a task
waits (NoModel, transient) instead of running.

Turns are stored vendor-neutral, so a task that began on Gemini can continue on a fallback provider, and
survives a restart:

    {"role": "user",  "text"}
    {"role": "model", "text", "calls": [{id, name, args, sig}]}
    {"role": "tool",  "results": [{id, name, result}]}

Gemini 3 attaches a thought signature to every function call and rejects the next request without it, so
signatures are kept with the history; a model that rejects another model's signatures after a fallback is
asked again without them.
"""
from __future__ import annotations

import base64
import json
import time


class NoModel(RuntimeError):
    """Nothing answered. `transient` means waiting is likely to help: quota, an overloaded model, a dropped
    connection, on-device mode switched on for a while — as opposed to no key at all."""

    def __init__(self, message: str, transient: bool):
        super().__init__(message)
        self.transient = transient


_NETWORK_HINTS = ("connecterror", "connection", "timed out", "timeout", "getaddrinfo",
                  "temporarily", "network", "unreachable", "reset by peer")


def IsNetwork(msg: str) -> bool:
    low = msg.lower()
    return any(h in low for h in _NETWORK_HINTS)


def ToGemini(turns: list, signatures: bool = True) -> list:
    from google.genai import types

    out = []
    for t in turns:
        if t["role"] == "user":
            out.append(types.Content(role="user", parts=[types.Part(text=t.get("text") or "")]))
        elif t["role"] == "model":
            parts = [types.Part(text=t["text"])] if t.get("text") else []
            for c in t.get("calls") or []:
                kw = {"function_call": types.FunctionCall(name=c["name"], args=c.get("args") or {})}
                if signatures and c.get("sig"):
                    kw["thought_signature"] = base64.b64decode(c["sig"])
                parts.append(types.Part(**kw))
            if parts:
                out.append(types.Content(role="model", parts=parts))
        elif t["role"] == "tool":
            out.append(types.Content(role="user", parts=[
                types.Part.from_function_response(name=r["name"], response={"result": r["result"]})
                for r in t["results"]]))
    return out


def ToOpenai(turns: list, system: str) -> list:
    msgs = [{"role": "system", "content": system}]
    for t in turns:
        if t["role"] == "user":
            msgs.append({"role": "user", "content": t.get("text") or ""})
        elif t["role"] == "model":
            m = {"role": "assistant", "content": t.get("text") or None}
            if t.get("calls"):
                m["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                    "name": c["name"], "arguments": json.dumps(c.get("args") or {})}}
                    for c in t["calls"]]
            msgs.append(m)
        elif t["role"] == "tool":
            msgs += [{"role": "tool", "tool_call_id": r["id"], "name": r["name"],
                      "content": str(r["result"])} for r in t["results"]]
    return msgs


def _AskGemini(model: str, system: str, turns: list, decls) -> dict:
    from google.genai import types

    from Brain import Gemini

    cfg = {"system_instruction": system,
           "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)}
    if decls:
        cfg["tools"] = [{"function_declarations": decls}]
    cl = Gemini.client(timeout_ms=120_000)
    try:
        resp = cl.models.generate_content(model=model, contents=ToGemini(turns),
                                          config=types.GenerateContentConfig(**cfg))
    except Exception as e:
        if "signature" not in str(e).lower():
            raise
        resp = cl.models.generate_content(model=model, contents=ToGemini(turns, signatures=False),
                                          config=types.GenerateContentConfig(**cfg))
    cand = (resp.candidates or [None])[0]
    text, calls = [], []
    for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
        if getattr(part, "thought", False):
            continue
        fc = getattr(part, "function_call", None)
        if fc is not None and fc.name:
            sig = getattr(part, "thought_signature", None)
            calls.append({"id": fc.id or f"call_{len(calls)}_{int(time.time() * 1000)}",
                          "name": fc.name, "args": dict(fc.args or {}),
                          "sig": base64.b64encode(sig).decode("ascii") if sig else ""})
        elif getattr(part, "text", None):
            text.append(part.text)
    if not text and not calls:
        raise RuntimeError(f"empty answer ({getattr(cand, 'finish_reason', 'no candidate')})")
    return {"text": "".join(text).strip(), "calls": calls}


def _AskProvider(model: str, system: str, turns: list, decls) -> dict:
    from Brain import Gemini
    from Brain.Settings import GetProviderConfig
    from Engines import Registry, Schema

    pid = model[len(Gemini.PROVIDER_PREFIX):]
    cfg = GetProviderConfig(pid)
    missing = Registry.MissingFields(pid, cfg)
    if missing:
        raise RuntimeError(f"404 not configured: {', '.join(missing)}")
    llm = Registry.build(pid, cfg)
    text, calls = llm.complete(ToOpenai(turns, system), tools=Schema.ToOpenai(decls) if decls else None,
                               timeout=120)
    return {"text": (text or "").strip(),
            "calls": [{"id": c.id or f"call_{i}", "name": c.name, "args": dict(c.args or {}), "sig": ""}
                      for i, c in enumerate(calls or [])]}


def Rungs() -> list[str]:
    """The models a background round may use, in order. Raises NoModel when there are none."""
    from Brain import Gemini

    if Gemini.BrainMode() == "local":
        raise NoModel("on-device mode is on: background tasks wait for Gemini to be allowed again",
                      transient=True)
    rungs: list = []
    if Gemini.api_key():
        ladder = [m for m in Gemini._LADDERS[Gemini.SMART]
                  if m != Gemini.LIVE and not m.startswith(Gemini.PROVIDER_PREFIX)]
        rungs = [m for m in ladder if not Gemini.Cooling(m)] or ladder
    provider = [r for r in Gemini._provider_rungs(Gemini.SMART) if r != Gemini.LOCAL_RUNG]
    rungs = (provider + rungs) if (provider and Gemini.ProviderFirst()) else (rungs + provider)
    if not rungs:
        raise NoModel("no Gemini key and no provider configured", transient=False)
    return rungs


def Ask(system: str, turns: list, decls: list | None) -> dict:
    """One model turn: {"text": str, "calls": [...]}. Raises NoModel."""
    from Brain import Gemini
    from System.ActionLoader import StripMeta

    decls = StripMeta(decls) if decls else None
    errors, transient, key_refused = [], False, False
    for model in Rungs():
        is_provider = model.startswith(Gemini.PROVIDER_PREFIX)
        if key_refused and not is_provider:
            continue
        try:
            if is_provider:
                return _AskProvider(model, system, turns, decls)
            return _AskGemini(model, system, turns, decls)
        except Exception as e:
            msg = str(e)
            errors.append(f"{model}: {msg[:120]}")
            if not is_provider and Gemini.IsKeyError(msg):
                key_refused = True             # every Gemini rung shares the key: no rung is to blame
            elif Gemini.IsQuotaError(msg):
                Gemini.Cool(model)
                transient = True
            elif Gemini.IsGoneError(msg):
                Gemini.Cool(model, Gemini._GONE_SECONDS)
            elif Gemini.IsUnavailableError(msg):
                Gemini.Cool(model, Gemini._UNAVAILABLE_SECONDS)
                transient = True
            elif IsNetwork(msg):
                transient = True
            print(f"[Tasks] {model} failed: {msg[:160]}")
    raise NoModel("no model answered — " + "; ".join(errors[-3:]), transient=transient)
