"""OpenAI-compatible response adapter. Stream fragments never become executable on their own."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

import httpx

from .netguard import pinned_target


class ModelFailure(Exception):
    def __init__(self, code: str, retryable: bool = False):
        self.code = code
        self.retryable = retryable


@dataclass
class Reply:
    text: str = ""
    calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    finish: str = ""
    model: str = ""


async def completion(base, key, body, timeout) -> Reply:
    target, headers, extensions = await asyncio.to_thread(pinned_target, base.rstrip("/") + "/chat/completions")
    headers.update(Authorization=f"Bearer {key}", Accept="text/event-stream")
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        async with client.stream("POST", target, headers=headers, extensions=extensions, json=body) as response:
            if response.status_code != 200:
                status = response.status_code
                code = f"http_{status}"
                if status in (400, 422):
                    sample = b""
                    async for chunk in response.aiter_bytes():
                        sample += chunk[:2048-len(sample)]
                        if len(sample) >= 2048:
                            break
                    lower = sample.lower()
                    if b"tool" in lower and any(word in lower for word in (b"not support", b"unknown parameter", b"unsupported")):
                        code = "tools_unsupported"
                raise ModelFailure(code, status >= 500 or status in (408, 429))
            if "text/event-stream" not in response.headers.get("content-type", "").lower():
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    payload.extend(chunk)
                    if len(payload) > 200_000:
                        raise ModelFailure("model_response_limit")
                data = json.loads(payload)
                first = data["choices"][0]
                message = first["message"]
                reply = Reply(text=message.get("content") or "", finish=first.get("finish_reason") or "")
                reply.calls = [{"id": call["id"], **call["function"]} for call in message.get("tool_calls", [])]
                apply_usage(reply, data)
                return checked(reply)
            return await collect(response.aiter_lines())


def apply_usage(reply: Reply, data: dict) -> None:
    usage = data.get("usage") or {}
    reply.input_tokens = max(0, int(usage.get("prompt_tokens") or 0))
    reply.output_tokens = max(0, int(usage.get("completion_tokens") or 0))


async def collect(lines) -> Reply:
    reply = Reply()
    calls: dict[int, dict] = {}
    size = 0
    data_lines: list[str] = []
    async for line in lines:
        size += len(line) + 1
        if size > 200_000:
            raise ModelFailure("model_response_limit")
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
        if line or not data_lines:
            continue
        payload = "\n".join(data_lines)
        data_lines = []
        if payload == "[DONE]":
            break
        data = json.loads(payload)
        if data.get("usage"):
            apply_usage(reply, data)
        choices = data.get("choices") or []
        if not choices:
            continue
        first = choices[0]
        delta = first.get("delta") or {}
        reply.finish = first.get("finish_reason") or reply.finish
        reply.text += delta.get("content") or ""
        for part in delta.get("tool_calls") or []:
            index = int(part["index"])
            if not 0 <= index < 16:
                raise ModelFailure("model_response_limit")
            call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
            call["id"] += part.get("id") or ""
            function = part.get("function") or {}
            for k in ("name", "arguments"):
                call[k] += function.get(k) or ""
    reply.calls = [calls[i] for i in sorted(calls)]
    return checked(reply)


def checked(reply):
    if reply.finish not in ("stop", "tool_calls", "length", "content_filter"):
        raise ModelFailure("model_incomplete")
    if reply.finish != "tool_calls":
        reply.calls = []
    if reply.finish in ("length", "content_filter"):
        raise ModelFailure("model_" + reply.finish)
    if len(reply.calls) > 16 or len(reply.text) > 20_000:
        raise ModelFailure("model_response_limit")
    return reply


def strict_tools(tools):
    """Strict schemas apply only to tools already meeting provider requirements."""
    def compatible(schema):
        if schema.get("type") == "object":
            props = schema.get("properties", {})
            if schema.get("additionalProperties") is not False or set(props) != set(schema.get("required", [])):
                return False
        for key in ("properties", "$defs"):
            if not all(compatible(item) for item in schema.get(key, {}).values()):
                return False
        if "items" in schema and not compatible(schema["items"]):
            return False
        return all(compatible(item) for item in schema.get("anyOf", []))

    return [{"type": tool["type"], "function": {**tool["function"], "strict": True}}
            if compatible(tool["function"]["parameters"]) else tool for tool in tools]
