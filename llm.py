"""The one place that talks to the local model server. Knows no job.

Settings it reads (settings.json, then settings.local.json beside it, which is never committed and wins):
  runtime   "ollama" (default) or "openai": any server that speaks the OpenAI chat API, such as Lemonade
  host      the server's address, for example http://127.0.0.1:11434 (Ollama) or http://127.0.0.1:13305 (Lemonade)
  model     the model's name on that server
  window    the context window in tokens
  options   optional, Ollama only: extra options, for example {"num_gpu": 0} to run on the processor and memory only
  request   optional, openai only: extra request fields, for example {"ctx_size": 4096} on Lemonade
            (options and request add fields; they never replace the ones the engine sets itself: the window, the answer room, the temperature, the model, the messages)
  api_key   optional: sent as a Bearer key
A call may carry a schema (a card that fills several fields): it is forced on the server (Ollama format, or a strict json_schema on an openai-style server); if the server refuses it, the call is made again without it.
Every call runs with temperature 0 and with the model's thinking turned off.
"""
import json, time, urllib.error, urllib.request

def _call(url, body=None, key=None, timeout=600):
    h = {"Content-Type": "application/json"}
    if key: h["Authorization"] = "Bearer " + key
    rq = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=h)
    return json.load(urllib.request.urlopen(rq, timeout=timeout))

def runtime(cfg):
    rt = (cfg.get("runtime") or "ollama").lower()
    if rt not in ("ollama", "openai"): raise ValueError("settings.json: runtime must be ollama or openai, not %s" % rt)
    return rt

def chat(cfg, messages, max_tokens, timeout=600, schema=None):
    """Asks the model once. Returns {"text", "in", "out", "seconds"}; "in" and "out" are token counts from the server.
    schema (optional): an object schema the server is asked to force the answer into; the result then also has "forced" (False when the server refused the schema and the call was made without it)."""
    if schema is not None: return _chat_forced(cfg, messages, max_tokens, timeout, schema)
    rt = runtime(cfg); host = cfg["host"].rstrip("/"); t0 = time.time()
    if rt == "ollama":
        opts = {"num_ctx": int(cfg["window"]), "num_predict": int(max_tokens), "temperature": 0.0}
        opts.update({k: v for k, v in (cfg.get("options") or {}).items() if k not in opts})
        d = _call(host + "/api/chat", {"model": cfg["model"], "stream": False, "think": False, "messages": messages, "options": opts}, cfg.get("api_key"), timeout)
        return {"text": d["message"].get("content") or "", "in": d.get("prompt_eval_count"), "out": d.get("eval_count"), "seconds": round(time.time() - t0, 2)}
    body = {"model": cfg["model"], "stream": False, "messages": messages, "max_tokens": int(max_tokens), "temperature": 0.0, "enable_thinking": False}
    body.update({k: v for k, v in (cfg.get("request") or {}).items() if k not in body})
    d = _call(host + "/v1/chat/completions", body, cfg.get("api_key"), timeout)
    u = d.get("usage") or {}; m = ((d.get("choices") or [{}])[0].get("message")) or {}
    return {"text": m.get("content") or "", "in": u.get("prompt_tokens"), "out": u.get("completion_tokens"), "seconds": round(time.time() - t0, 2)}

def _chat_forced(cfg, messages, max_tokens, timeout, schema):
    """The same call as chat, with the answer forced into an object schema: Ollama's format, or on an OpenAI-style server (Lemonade) a strict json_schema response format.
    A refusal from the server (an HTTP error) is answered by making the call again without the schema."""
    rt = runtime(cfg); host = cfg["host"].rstrip("/"); t0 = time.time()
    try:
        if rt == "ollama":
            opts = {"num_ctx": int(cfg["window"]), "num_predict": int(max_tokens), "temperature": 0.0}
            opts.update({k: v for k, v in (cfg.get("options") or {}).items() if k not in opts})
            d = _call(host + "/api/chat", {"model": cfg["model"], "stream": False, "think": False, "messages": messages, "options": opts, "format": schema}, cfg.get("api_key"), timeout)
            return {"text": d["message"].get("content") or "", "in": d.get("prompt_eval_count"), "out": d.get("eval_count"), "seconds": round(time.time() - t0, 2), "forced": True}
        body = {"model": cfg["model"], "stream": False, "messages": messages, "max_tokens": int(max_tokens), "temperature": 0.0, "enable_thinking": False,
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "strict": True, "schema": schema}}}
        body.update({k: v for k, v in (cfg.get("request") or {}).items() if k not in body})
        d = _call(host + "/v1/chat/completions", body, cfg.get("api_key"), timeout)
        u = d.get("usage") or {}; m = ((d.get("choices") or [{}])[0].get("message")) or {}
        return {"text": m.get("content") or "", "in": u.get("prompt_tokens"), "out": u.get("completion_tokens"), "seconds": round(time.time() - t0, 2), "forced": True}
    except urllib.error.HTTPError:
        r = chat(cfg, messages, max_tokens, timeout)
        r["forced"] = False; r["seconds"] = round(time.time() - t0, 2)
        return r

def loaded(cfg):
    """The models the server holds in memory now, for the watchers: [{"name", "size", "size_vram"}]. Empty when the server does not say."""
    host = cfg["host"].rstrip("/")
    try:
        if runtime(cfg) == "ollama":
            d = _call(host + "/api/ps", timeout=2)
            return [{"name": m.get("name") or m.get("model"), "size": m.get("size"), "size_vram": m.get("size_vram")} for m in d.get("models") or []]
        d = _call(host + "/v1/health", key=cfg.get("api_key"), timeout=2)
        out = []
        for m in d.get("all_models_loaded") or d.get("models") or []:
            if isinstance(m, dict): out.append({"name": m.get("model_name") or m.get("name") or m.get("id"), "size": None, "size_vram": None})
        if not out and d.get("model_loaded"): out.append({"name": d["model_loaded"], "size": None, "size_vram": None})
        return out
    except Exception:
        return []
