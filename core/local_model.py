"""A language model on this computer (LM Studio). Personal texts never leave the machine."""
import json
import re
import urllib.request
from urllib.parse import urlsplit


class ModelUnavailable(Exception):
    pass


class BadAnswer(ModelUnavailable):
    """The model answered, but not usably: another attempt may help."""


class LocalModel:
    def __init__(self, url, name, timeout=240):
        if urlsplit(url).scheme != "http" or urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ModelUnavailable("only a model on this computer may be used")
        self.url, self.name, self.timeout = url.rstrip("/"), name, timeout

    def ask(self, system, user, schema, limit=1600, temperature=0.3):
        body = {
            "model": self.name,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": limit,
            "reasoning_effort": "none",
            "ttl": 900,
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "strict": True, "schema": schema}},
        }
        request = urllib.request.Request(
            f"{self.url}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        # Proxy settings of the environment must not carry the text elsewhere.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_000)
        except (OSError, ValueError) as exc:
            raise ModelUnavailable(type(exc).__name__) from None
        try:
            text = json.loads(raw)["choices"][0]["message"]["content"]
            data = json.loads(re.sub(r"<think>.*?</think>", "", text or "", flags=re.S))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise BadAnswer(type(exc).__name__) from None
        if not isinstance(data, dict):
            raise BadAnswer("unexpected answer")
        return data
