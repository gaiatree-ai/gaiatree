# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
"""The one place that talks to the local model server. Knows no job.

Settings it reads (settings.json, then settings.local.json beside it, which is never committed and wins):
  runtime   "ollama" (default) or "openai": any server that speaks the OpenAI chat API, such as Lemonade
  host      the server's address, for example http://127.0.0.1:11434 (Ollama) or http://127.0.0.1:13305 (Lemonade)
  model     the model's name on that server
  window    the context window in tokens
  options   optional, Ollama only: extra options, for example {"num_gpu": 0} to run on the processor and memory only
  request   optional, openai only: extra request fields, for example {"ctx_size": 4096} on Lemonade
            (options and request add fields; they never replace the ones the engine sets itself: the window, the answer room, the temperature, the model, the messages, and on Ollama truncate)
  api_key   optional: sent as a Bearer key
A call may carry a schema (a card that fills several fields): it is forced on the server (Ollama format, or a strict json_schema on an openai-style server); if the server refuses it, the call is made again without it.
Every call runs with temperature 0 and with the model's thinking turned off.

Sizes (count): exact only when the server renders and tokenizes the whole chat with matching template settings. Tokenized message contents plus learned template overhead are estimates.
  With llama-server's /apply-template the whole chat is laid out by the server and counted as it is. Otherwise each message is counted and the tokens the
  chat template adds are learned once from the same server (one 1-token call per sequence of roles, kept for the life of the process).
  A server without a counter (Ollama today) gets the estimate: about 4 characters a token, plus 20 for the chat markers. A server is asked once per model whether it has one.
The loaded window (loaded_window): the context the server says the model is loaded with (Lemonade's health list, llama-server's /props, Ollama's /api/ps), else None.
Long requests: refusals stop the run, but silent cutting cannot be excluded on servers that ignore refusal settings. Ollama requests carry truncate false (honored where the server supports it; it is not in Ollama's chat documentation), and a
server's "too long for the context" answer is raised as TooLong with the server's two numbers.
"""
import json, re, time, urllib.error, urllib.request

class TooLong(Exception):
    """The model server refused a request that is longer than the context the model is loaded with. Nothing was answered.
    tokens: the request's size the server counted; window: the context it has. Either is None when the server did not say."""
    def __init__(self, tokens, window, text):
        Exception.__init__(self, text); self.tokens = tokens; self.window = window; self.text = text

_TOO_LONG = re.compile(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)")

def _refusal(raw):
    """a server's answer to an HTTP error -> TooLong when it says the request is longer than the context, else None.
    Shapes known: llama-server and Lemonade (error code context_length_exceeded or type exceed_context_size_error, with n_ctx and n_prompt_tokens), Ollama (the error text)."""
    try: d = json.loads(raw)
    except ValueError: d = None
    nums, codes, texts = {}, set(), []
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("n_ctx", "n_prompt_tokens") and isinstance(v, int) and not isinstance(v, bool): nums.setdefault(k, v)
                elif k in ("code", "type") and isinstance(v, str): codes.add(v)
                elif k in ("message", "error") and isinstance(v, str): texts.append(v)
                else: walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(d)
    m = next((m for m in (_TOO_LONG.search(t) for t in texts + [raw]) if m), None)
    if not (codes & {"context_length_exceeded", "exceed_context_size_error"} or m): return None
    tokens = nums.get("n_prompt_tokens", int(m.group(1)) if m else None); window = nums.get("n_ctx", int(m.group(2)) if m else None)
    return TooLong(tokens, window, (texts[0] if texts else raw)[:300])

def _call(url, body=None, key=None, timeout=600):
    if not url.lower().startswith(("http://", "https://")): raise ValueError("settings.json: host must start with http:// or https://")   # never a file or another kind of address
    h = {"Content-Type": "application/json"}
    if key: h["Authorization"] = "Bearer " + key
    rq = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=h)
    try: return json.load(urllib.request.urlopen(rq, timeout=timeout))
    except urllib.error.HTTPError as e:
        try: raw = e.read().decode("utf-8", "replace")
        except Exception: raw = ""
        t = _refusal(raw) if e.code in (400, 413, 500) else None
        if t is not None: raise t
        raise

def runtime(cfg):
    rt = (cfg.get("runtime") or "ollama").lower()
    if rt not in ("ollama", "openai"): raise ValueError("settings.json: runtime must be ollama or openai, not %s" % rt)
    return rt

def _ollama_body(cfg, messages, max_tokens):
    opts = {"num_ctx": int(cfg["window"]), "num_predict": int(max_tokens), "temperature": 0.0}
    opts.update({k: v for k, v in (cfg.get("options") or {}).items() if k not in opts and k != "truncate"})
    return {"model": cfg["model"], "stream": False, "think": False, "messages": messages, "options": opts, "truncate": False}   # asks the server to refuse; support depends on the server

def _openai_body(cfg, messages, max_tokens):
    body = {"model": cfg["model"], "stream": False, "messages": messages, "max_tokens": int(max_tokens), "temperature": 0.0, "enable_thinking": False}
    body.update({k: v for k, v in (cfg.get("request") or {}).items() if k not in body})
    return body

def _ollama_out(d, t0):
    return {"text": d["message"].get("content") or "", "in": d.get("prompt_eval_count"), "out": d.get("eval_count"), "seconds": round(time.time() - t0, 2), "stop": d.get("done_reason")}

def _openai_out(d, t0):
    u = d.get("usage") or {}; c0 = (d.get("choices") or [{}])[0]; m = c0.get("message") or {}
    return {"text": m.get("content") or "", "in": u.get("prompt_tokens"), "out": u.get("completion_tokens"), "seconds": round(time.time() - t0, 2), "stop": c0.get("finish_reason")}

def chat(cfg, messages, max_tokens, timeout=600, schema=None):
    """Asks the model once. Returns {"text", "in", "out", "seconds", "stop"}; "in" and "out" are token counts from the server, "stop" why the answer ended as the
    server gives it ("length" when it hit the answer room). A recognized server refusal raises TooLong; servers may ignore refusal settings.
    schema (optional): an object schema the server is asked to force the answer into; the result then also has "forced" (False when the server refused the schema and the call was made without it)."""
    if schema is not None: return _chat_forced(cfg, messages, max_tokens, timeout, schema)
    rt = runtime(cfg); host = cfg["host"].rstrip("/"); t0 = time.time()
    if rt == "ollama": return _ollama_out(_call(host + "/api/chat", _ollama_body(cfg, messages, max_tokens), cfg.get("api_key"), timeout), t0)
    return _openai_out(_call(host + "/v1/chat/completions", _openai_body(cfg, messages, max_tokens), cfg.get("api_key"), timeout), t0)

def _chat_forced(cfg, messages, max_tokens, timeout, schema):
    """The same call as chat, with the answer forced into an object schema: Ollama's format, or on an OpenAI-style server (Lemonade) a strict json_schema response format.
    A refusal of the schema from the server (an HTTP error) is answered by making the call again without it. A request too long for the context (TooLong) is not retried."""
    rt = runtime(cfg); host = cfg["host"].rstrip("/"); t0 = time.time()
    try:
        if rt == "ollama":
            body = _ollama_body(cfg, messages, max_tokens); body["format"] = schema
            r = _ollama_out(_call(host + "/api/chat", body, cfg.get("api_key"), timeout), t0)
        else:
            body = _openai_body(cfg, messages, max_tokens)
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "strict": True, "schema": schema}}
            r = _openai_out(_call(host + "/v1/chat/completions", body, cfg.get("api_key"), timeout), t0)
        r["forced"] = True; return r
    except urllib.error.HTTPError:
        r = chat(cfg, messages, max_tokens, timeout)
        r["forced"] = False; r["seconds"] = round(time.time() - t0, 2)
        return r

# ---------- sizes: the server's own token counter where it has one
TOKENIZE = ("/v1/tokenize", "/api/v1/tokenize", "/tokenize")   # Lemonade answers the first two, a bare llama-server the last
_TOK = {}    # (runtime, host, model) -> {"path": the counter's address, None when the server has none, "?" not asked yet; "template": True, False or "?" for /apply-template}
_TMPL = {}   # (runtime, host, model, roles) -> the tokens the chat template adds around messages with those roles, None when it could not be learned

def _server(cfg):
    rt = runtime(cfg); host = cfg["host"].rstrip("/")
    return rt, host, _TOK.setdefault((rt, host, cfg.get("model")), {"path": "?", "template": "?"})   # per model: a server may count for one model and not for another

def tokens(cfg, text, special=False):
    """the number of tokens in text by the model server's own tokenizer, or None when the server has none (asked once per server and model) or does not answer.
    special: count the text as a whole prompt (special tokens read as such, the start token added), for a chat the server laid out itself"""
    rt, host, k = _server(cfg)
    if rt != "openai" or k["path"] is None: return None   # Ollama has no token counter (its /api/tokenize is not there)
    body = {"content": text, "model": cfg.get("model")}   # the model named, for a server that holds several
    if special: body.update(add_special=True, parse_special=True)
    for p in (TOKENIZE if k["path"] == "?" else (k["path"],)):
        try: d = _call(host + p, body, cfg.get("api_key"), 60)
        except urllib.error.HTTPError: continue
        except Exception: return None   # the server does not answer now: nothing is decided about it
        if isinstance(d, dict) and isinstance(d.get("tokens"), list): k["path"] = p; return len(d["tokens"])
    if k["path"] == "?": k["path"] = None
    return None

def _template_tokens(cfg, roles):
    """the tokens the chat template adds around messages with these roles, learned from the server: one 1-token call of one-character messages, the server's prompt count
    minus the counted contents. Kept for the life of the process; None (and not asked again) when it cannot be learned."""
    rt, host, _k = _server(cfg); key = (rt, host, cfg.get("model"), tuple(roles), json.dumps(cfg.get("request") or {}, sort_keys=True))
    if key in _TMPL: return _TMPL[key]
    _TMPL[key] = None
    try:
        one = tokens(cfg, ".")
        r = chat(cfg, [{"role": x, "content": "."} for x in roles], 1, timeout=120)
        if one is not None and isinstance(r.get("in"), int) and r["in"] - one * len(roles) >= 0: _TMPL[key] = r["in"] - one * len(roles)
    except Exception: pass
    return _TMPL[key]

def count(cfg, messages):
    """The size of a chat in tokens before it is sent: {"tokens", "exact", "how"}. Exact for the server-rendered whole chat; learned overhead remains an estimate. Never raises."""
    est = sum((len(m.get("content") or "") + 3) // 4 for m in messages) + 20
    out = {"tokens": est, "exact": False, "how": "estimate: about 4 characters a token, plus 20 for the chat markers"}
    try:
        rt, host, k = _server(cfg)
        first = tokens(cfg, messages[0].get("content") or "") if messages else None
        if first is None: out["how"] += " (the model server has no token counter)"; return out
        if k["template"] is not False:   # llama-server lays the whole chat out itself: counted as it is, with no template guess
            try: d = _call(host + "/apply-template", _openai_body(cfg, messages, 1), cfg.get("api_key"), 60)
            except urllib.error.HTTPError: d = None; k["template"] = False if k["template"] == "?" else k["template"]
            except Exception: d = None
            if isinstance(d, dict) and isinstance(d.get("prompt"), str):
                k["template"] = True; n = tokens(cfg, d["prompt"], special=True)
                if n is not None: return {"tokens": n, "exact": True, "how": "exact: the model server's tokenizer on the whole chat as the server lays it out"}
            elif d is not None and k["template"] == "?": k["template"] = False
        each = [first] + [tokens(cfg, m.get("content") or "") for m in messages[1:]]
        if any(n is None for n in each): return out
        fixed = _template_tokens(cfg, [m.get("role") for m in messages])
        if fixed is None: out["how"] += " (the chat template's tokens could not be learned from the model server)"; return out
        return {"tokens": sum(each) + fixed, "exact": False, "tokenized_messages": True, "how": "estimate: tokenized messages plus %d learned template tokens; content can change the template" % fixed}
    except Exception:
        return out

def _same(a, b):
    """the same model name, allowing Ollama's :latest"""
    if not a or not b: return False
    return a == b or a == b + ":latest" or b == a + ":latest"

def _whole(n):
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None

def loaded_window(cfg, timeout=2):
    """The context window the model in settings is loaded with, as the server says (Lemonade's health list ctx_size, llama-server's /props n_ctx, Ollama's /api/ps context_length).
    None when the server does not say (the model is not loaded, or the server has no such list). Never raises."""
    try:
        rt = runtime(cfg); host = cfg["host"].rstrip("/"); want = cfg.get("model") or ""
        if rt == "ollama":
            d = _call(host + "/api/ps", timeout=timeout)
            for m in d.get("models") or []:
                if isinstance(m, dict) and (_same(m.get("name"), want) or _same(m.get("model"), want)): return _whole(m.get("context_length"))
            return None
        for p in ("/v1/health", "/api/v1/health"):
            try: d = _call(host + p, key=cfg.get("api_key"), timeout=timeout)
            except Exception: continue
            for m in (d.get("all_models_loaded") or []) if isinstance(d, dict) else []:
                if isinstance(m, dict) and _same(m.get("model_name"), want): return _whole((m.get("recipe_options") or {}).get("ctx_size"))
            if isinstance(d, dict) and d.get("all_models_loaded") is not None: return None   # Lemonade answered: the model is not loaded now
            break
        d = _call(host + "/props", key=cfg.get("api_key"), timeout=timeout)   # a bare llama-server holds one model
        return _whole((d.get("default_generation_settings") or {}).get("n_ctx")) if isinstance(d, dict) else None
    except Exception:
        return None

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
