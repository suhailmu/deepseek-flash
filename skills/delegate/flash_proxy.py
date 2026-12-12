"""A local pass-through proxy to OpenRouter for flash_job.py (adapted from setup_smoke/proxy.py).

OpenCode gets a one-time dummy token, never the real key, so nothing the agent runs can read the key.
The proxy refuses any request that does not carry exactly that token, refuses any model or host pin
other than the allowed ones, stops at a spending cap, swaps in the real OpenRouter key, forwards the
request byte for byte, streams the response back unchanged, and logs per request: path, requested
model, whether the body pins a provider, the host OpenRouter reports, cost, generation id. Headers and
the key are never logged.
"""
import http.server, json, re, socketserver, threading, time, urllib.request, urllib.error

UPSTREAM = "https://openrouter.ai"
# the only requests OpenCode makes (seen in the setup smoke runs); everything else is refused
POST_PATH = "/api/v1/chat/completions"
GET_PATH = re.compile(r"^/api/v1/models(/[A-Za-z0-9_-]+)*(\?[A-Za-z0-9=&_-]*)?$")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the key to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)
DROP_IN = {"host", "authorization", "x-api-key", "content-length", "accept-encoding", "connection",
           "proxy-connection", "keep-alive", "te", "trailer", "upgrade"}
PASS_OUT = {"content-type", "x-generation-id", "cache-control", "retry-after"}


def _carries_key(path, headers, body, key):
    """A tripwire for the key in a request: the path, any header, the raw body or the decoded JSON body."""
    if key in path or any(key in v for v in headers.values()) or (body and key.encode() in body):
        return True
    try:
        return key in json.dumps(json.loads(body), ensure_ascii=False)
    except Exception:
        return False


def make_server(real_key, dummy, log_path, port=0, cap_usd=0.40, allowed_models=None, required_pin=None):
    lock = threading.Lock()
    one_at_a_time = threading.Lock()  # POSTs run one by one, so the cap can be passed by one request only
    spent = [0.0]
    halted = [None]
    inflight = [0]  # POSTs received (queued or upstream) whose cost is not yet recorded
    closed = [None]  # set when the job ends: nothing more is sent upstream

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # close-delimited responses: simple and safe for streaming

        def log_message(self, *a):
            pass

        def _record(self, rec):
            with lock, open(log_path, "a") as f:
                f.write(json.dumps(rec).replace(real_key, "[REDACTED]") + "\n")

        def _handle(self, method):
            t0 = time.time()
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else None
            auth = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            xkey = (self.headers.get("x-api-key") or "").strip()
            rec = {"ts": round(t0, 3), "method": method, "path": self.path}
            if body:
                try:
                    j = json.loads(body)
                    rec.update(model=j.get("model"), stream=bool(j.get("stream")), provider_in_body=j.get("provider"),
                               max_tokens=j.get("max_tokens") or j.get("max_completion_tokens"),
                               n_messages=len(j.get("messages") or []), n_tools=len(j.get("tools") or []),
                               thinking=j.get("thinking"), reasoning=j.get("reasoning"))
                    # does the client send earlier reasoning back? (counts only; no content is logged)
                    am = [m for m in (j.get("messages") or []) if isinstance(m, dict) and m.get("role") == "assistant"]

                    def _has_reasoning(m):
                        if any(m.get(k) for k in ("reasoning", "reasoning_content", "reasoning_details")):
                            return True
                        c = m.get("content")
                        return isinstance(c, list) and any(isinstance(x, dict) and x.get("type") in
                                                           ("thinking", "redacted_thinking", "reasoning") for x in c)
                    rec.update(assistant_msgs=len(am), assistant_with_reasoning=sum(map(_has_reasoning, am)))
                except Exception:
                    rec["body_unparsed"] = True
            path_ok = (method == "POST" and self.path == POST_PATH) or (method == "GET" and GET_PATH.match(self.path))
            if not path_ok:
                rec.update(status=400, refused="path is not one the job needs")
                self._record(rec)
                self.send_response(400); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(b'{"error":{"message":"refused by flash_job proxy: path not allowed"}}')
                return
            if dummy not in (auth, xkey):
                rec.update(status=401, refused="credential is not the job's dummy token")
                self._record(rec)
                self.send_response(401); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(b'{"error":{"message":"refused by flash_job proxy"}}')
                return
            if _carries_key(self.path, self.headers, body, real_key):
                rec.update(status=403, refused="the request carries the real key")
                self._record(rec)
                self.send_response(403); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(b'{"error":{"message":"refused by flash_job proxy"}}')
                return
            if method == "POST" and (allowed_models is not None or required_pin is not None):
                try:
                    j = json.loads(body or b"{}")
                except ValueError:
                    j = {}
                bad = None
                if allowed_models is not None and j.get("model") not in allowed_models:
                    bad = f"model {j.get('model')!r} is not allowed"
                elif required_pin is not None and j.get("provider") != required_pin:
                    bad = "request does not carry the required host pin"
                if bad:
                    rec.update(status=403, refused=bad)
                    self._record(rec)
                    self.send_response(403); self.send_header("Content-Type", "application/json"); self.end_headers()
                    self.wfile.write(b'{"error":{"message":"refused by flash_job proxy: model or host not allowed"}}')
                    return
            if method == "POST":
                with lock:  # counted from arrival, so a request queued behind another is never missed
                    inflight[0] += 1
                try:
                    with one_at_a_time:
                        self._forward(method, body, rec, t0)
                finally:
                    with lock:
                        inflight[0] -= 1
            else:
                self._forward(method, body, rec, t0)

        def _forward(self, method, body, rec, t0):
            with lock:
                stop = closed[0] or halted[0]
            if method == "POST" and (spent[0] >= cap_usd or stop):
                rec.update(status=402, refused=stop or f"per-run cap ${cap_usd} reached")
                self._record(rec)
                self.send_response(402); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(b'{"error":{"message":"flash_job spending cap reached"}}')
                return
            hdrs = {k: v for k, v in self.headers.items() if k.lower() not in DROP_IN}
            hdrs["Authorization"] = "Bearer " + real_key
            hdrs["Accept-Encoding"] = "identity"
            req = urllib.request.Request(UPSTREAM + self.path, data=body, headers=hdrs, method=method)
            buf = bytearray()
            try:
                resp = OPENER.open(req, timeout=900)
                status = resp.status
            except urllib.error.HTTPError as e:
                resp, status = e, e.code
            except Exception as e:
                rec.update(status=599, error=str(e)[:300]); self._record(rec)
                if method == "POST":
                    halted[0] = "an upstream request failed after it was sent; its cost is unknown"
                self.send_response(502); self.end_headers(); return
            # From here on, the request is billed: whatever happens to either connection, the cost is
            # counted (or, with no cost found, further requests are refused).
            client_ok = True
            try:
                try:
                    self.send_response(status)
                    for k, v in resp.headers.items():
                        if k.lower() in PASS_OUT:
                            self.send_header(k, v)
                    self.end_headers()
                except OSError:
                    client_ok = False
                while True:
                    chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                    if not chunk:
                        break
                    if len(buf) < 8_000_000:
                        buf.extend(chunk)
                    if client_ok:  # a client that hangs up does not stop the reading: the cost comes last
                        try:
                            self.wfile.write(chunk); self.wfile.flush()
                        except OSError:
                            client_ok = False
            except Exception as e:
                rec["error"] = str(e)[:300]
            finally:
                self._account(method, status, resp, buf, rec, t0, client_ok)

        def _account(self, method, status, resp, buf, rec, t0, client_ok):
            text = buf.decode("utf-8", "replace")
            prov = re.findall(r'"provider"\s*:\s*"([^"]+)"', text)
            models = re.findall(r'"model"\s*:\s*"([^"]+)"', text)
            costs = re.findall(r'"cost"\s*:\s*([0-9.eE+-]+)', text)
            # did this response carry reasoning? (chat-completions deltas or an Anthropic thinking block)
            rec["resp_reasoning"] = bool(re.search(r'"reasoning"\s*:\s*"[^"]', text)
                                         or re.search(r'"reasoning_content"\s*:\s*"[^"]', text)
                                         or re.search(r'"type"\s*:\s*"thinking"', text))
            rec.update(status=status, gen_id=resp.headers.get("X-Generation-Id"),
                       served_by=sorted(set(prov)), served_model=sorted(set(models))[:3],
                       cost=float(costs[-1]) if costs else None, wall_s=round(time.time() - t0, 2),
                       resp_bytes=len(buf), client_got_all=client_ok)
            if rec["cost"] is not None:
                with lock:
                    spent[0] += rec["cost"]
            elif method == "POST" and status < 400:
                halted[0] = "a response carried no cost, so spending cannot be tracked"
            if status >= 400:
                rec["error_body"] = text[:400].replace(real_key, "[REDACTED]")
            self._record(rec)

        def do_POST(self):
            self._handle("POST")

        def do_GET(self):
            self._handle("GET")

    class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = S(("127.0.0.1", port), H)
    srv.spent = spent
    srv.inflight = inflight

    def stop_forwarding():
        """After this, every request not yet sent upstream is refused (402), so none can be billed unseen."""
        with lock:
            closed[0] = "the job had ended"
    srv.stop_forwarding = stop_forwarding
    return srv
