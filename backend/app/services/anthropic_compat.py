"""Anthropic <-> OpenAI 协议转换

集中放置 /v1/messages 需要的转换逻辑，便于单元测试：

- ``anthropic_to_openai``: Anthropic Messages 请求 → OpenAI Chat Completions 请求
  （system、tools、tool_use / tool_result、图片、常用采样参数）
- ``openai_to_anthropic``: OpenAI 非流式响应 → Anthropic message
- ``AnthropicStreamConverter``: OpenAI SSE 流 → Anthropic SSE 事件流（按行缓冲，
  兼容跨网络 chunk 的半行；输出完整事件序列 message_start → content_block_* →
  message_delta → message_stop）
- ``extract_first_user_text``: 提取首条 user 文本（用于粘性会话 key）
"""
from __future__ import annotations

import codecs
import json
import uuid
from typing import Any, Optional

STOP_REASON_MAP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "content_filter": "content_filter",
}


def map_stop_reason(reason: Optional[str]) -> str:
    if not reason:
        return "end_turn"
    return STOP_REASON_MAP.get(reason, "end_turn")


def extract_first_user_text(body: dict) -> str:
    """提取第一条 user 消息的纯文本（同时兼容 OpenAI 与 Anthropic 的 content 形态）。"""
    for msg in body.get("messages", []) or []:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            return "".join(parts)
        return ""
    return ""


def _flatten_text(content: Any) -> str:
    """把 Anthropic 的 content（str 或 block 数组）里的文本拍平。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n".join(p for p in parts if p)
    return str(content)


def _anthropic_image_to_openai_part(block: dict) -> Optional[dict]:
    source = block.get("source") or {}
    if source.get("type") == "base64":
        media_type = source.get("media_type", "image/png")
        data = source.get("data", "")
        return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}}
    if source.get("type") == "url" and source.get("url"):
        return {"type": "image_url", "image_url": {"url": source["url"]}}
    return None


def _convert_assistant_message(content: Any) -> dict:
    if isinstance(content, str):
        return {"role": "assistant", "content": content}
    texts = []
    tool_calls = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            texts.append(block.get("text", ""))
        elif block_type == "tool_use":
            arguments = block.get("input")
            tool_calls.append({
                "id": block.get("id") or f"call_{uuid.uuid4().hex[:24]}",
                "type": "function",
                "function": {
                    "name": block.get("name", ""),
                    "arguments": json.dumps(arguments if arguments is not None else {}, ensure_ascii=False),
                },
            })
    message: dict = {"role": "assistant", "content": "".join(texts) if texts else None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    if message["content"] is None and not tool_calls:
        message["content"] = ""
    return message


def _convert_user_message(content: Any) -> list[dict]:
    """Anthropic user 消息 → 可能展开成多条 OpenAI 消息（tool_result 在前，user 文本/图片在后）。"""
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    tool_messages: list[dict] = []
    parts: list[dict] = []
    for block in content or []:
        if isinstance(block, str):
            parts.append({"type": "text", "text": block})
            continue
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            parts.append({"type": "text", "text": block.get("text", "")})
        elif block_type == "tool_result":
            tool_messages.append({
                "role": "tool",
                "tool_call_id": block.get("tool_use_id", ""),
                "content": _flatten_text(block.get("content")),
            })
        elif block_type == "image":
            part = _anthropic_image_to_openai_part(block)
            if part:
                parts.append(part)
    out = tool_messages
    has_image = any(p.get("type") == "image_url" for p in parts)
    if has_image:
        out.append({"role": "user", "content": parts})
    else:
        text = "".join(p.get("text", "") for p in parts)
        if text or not tool_messages:
            out.append({"role": "user", "content": text})
    return out


def anthropic_to_openai(body: dict) -> dict:
    """Anthropic /v1/messages 请求体 → OpenAI /v1/chat/completions 请求体。"""
    messages: list[dict] = []

    system = body.get("system")
    if system:
        system_text = _flatten_text(system)
        if system_text:
            messages.append({"role": "system", "content": system_text})

    for msg in body.get("messages", []) or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content", "")
        if role == "assistant":
            messages.append(_convert_assistant_message(content))
        elif role == "system":
            messages.append({"role": "system", "content": _flatten_text(content)})
        else:
            messages.extend(_convert_user_message(content))

    result: dict = {"model": body.get("model", "auto"), "messages": messages}

    if body.get("max_tokens") is not None:
        result["max_tokens"] = body["max_tokens"]
    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            result[key] = body[key]
    if body.get("stop_sequences"):
        result["stop"] = body["stop_sequences"]
    result["stream"] = bool(body.get("stream", False))

    # tools: Anthropic {"name","description","input_schema"} → OpenAI function tool
    openai_tools = []
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            # 跳过 Anthropic 服务端工具（如 web_search_20250305，没有 name/input_schema）
            continue
        openai_tools.append({
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
            },
        })
    if openai_tools:
        result["tools"] = openai_tools
        choice = body.get("tool_choice")
        if isinstance(choice, dict):
            choice_type = choice.get("type")
            if choice_type == "auto":
                result["tool_choice"] = "auto"
            elif choice_type == "any":
                result["tool_choice"] = "required"
            elif choice_type == "none":
                result["tool_choice"] = "none"
            elif choice_type == "tool" and choice.get("name"):
                result["tool_choice"] = {"type": "function", "function": {"name": choice["name"]}}
    return result


def _parse_tool_arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def openai_to_anthropic(resp_data: dict, model: str, request_id: str) -> dict:
    """OpenAI 非流式响应 → Anthropic message。"""
    choice = (resp_data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content_raw = message.get("content")
    anthropic_content: list[dict] = []

    if isinstance(content_raw, str) and content_raw:
        anthropic_content.append({"type": "text", "text": content_raw})
    elif isinstance(content_raw, list):
        anthropic_content.extend(content_raw)

    for tool_call in message.get("tool_calls") or []:
        function = tool_call.get("function") or {}
        anthropic_content.append({
            "type": "tool_use",
            "id": tool_call.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
            "name": function.get("name", ""),
            "input": _parse_tool_arguments(function.get("arguments")),
        })

    finish_reason = choice.get("finish_reason", "stop")
    if not anthropic_content:
        anthropic_content.append({"type": "text", "text": content_raw or ""})

    usage = resp_data.get("usage") or {}
    return {
        "id": f"msg_{request_id[:8]}",
        "type": "message",
        "role": "assistant",
        "content": anthropic_content,
        "model": model,
        "stop_reason": map_stop_reason(finish_reason),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class AnthropicStreamConverter:
    """增量把 OpenAI SSE 字节流转换成 Anthropic SSE 事件流。

    用法::

        conv = AnthropicStreamConverter(model="claude-x", request_id=rid)
        yield conv.start()
        for chunk in chunks:
            out = conv.feed(chunk)
            if out:
                yield out
        yield conv.finish()

    - 内部按 ``\\n`` 缓冲，跨 chunk 的半个 SSE 行不会丢
    - 使用增量 UTF-8 解码器，避免多字节字符被字节边界切断
    - 同一时间只打开一个文本块；工具调用按 OpenAI ``tool_calls[].index`` 映射到独立块
    - ``finish()`` 幂等，重复调用返回空字符串
    """

    def __init__(self, model: str, request_id: str):
        self.model = model
        self.message_id = f"msg_{request_id[:8]}" if request_id else f"msg_{uuid.uuid4().hex[:8]}"
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._started = False
        self._finished = False
        self._next_block_index = 0
        self._text_block_index: Optional[int] = None
        self._open_blocks: list[int] = []
        self._tool_blocks: dict[int, int] = {}
        self._finish_reason: Optional[str] = None
        self._usage: dict = {}

    # -- 事件构造 ---------------------------------------------------------
    def start(self) -> str:
        if self._started:
            return ""
        self._started = True
        return _sse("message_start", {
            "type": "message_start",
            "message": {
                "id": self.message_id,
                "type": "message",
                "role": "assistant",
                "model": self.model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        })

    def _open_text_block(self) -> str:
        index = self._next_block_index
        self._next_block_index += 1
        self._text_block_index = index
        self._open_blocks.append(index)
        return _sse("content_block_start", {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "text", "text": ""},
        })

    def _handle_chunk(self, obj: dict) -> str:
        out = []
        usage = obj.get("usage")
        if isinstance(usage, dict) and usage:
            self._usage = usage

        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str) and content:
                if self._text_block_index is None:
                    out.append(self._open_text_block())
                out.append(_sse("content_block_delta", {
                    "type": "content_block_delta",
                    "index": self._text_block_index,
                    "delta": {"type": "text_delta", "text": content},
                }))

            for tool_call in delta.get("tool_calls") or []:
                tool_index = tool_call.get("index", 0)
                function = tool_call.get("function") or {}
                block_index = self._tool_blocks.get(tool_index)
                if block_index is None:
                    block_index = self._next_block_index
                    self._next_block_index += 1
                    self._tool_blocks[tool_index] = block_index
                    self._open_blocks.append(block_index)
                    out.append(_sse("content_block_start", {
                        "type": "content_block_start",
                        "index": block_index,
                        "content_block": {
                            "type": "tool_use",
                            "id": tool_call.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
                            "name": function.get("name", ""),
                            "input": {},
                        },
                    }))
                arguments = function.get("arguments")
                if isinstance(arguments, str) and arguments:
                    out.append(_sse("content_block_delta", {
                        "type": "content_block_delta",
                        "index": block_index,
                        "delta": {"type": "input_json_delta", "partial_json": arguments},
                    }))

            if choice.get("finish_reason"):
                self._finish_reason = choice["finish_reason"]
        return "".join(out)

    def feed(self, chunk: bytes | str) -> str:
        if self._finished:
            return ""
        if isinstance(chunk, (bytes, bytearray)):
            text = self._decoder.decode(bytes(chunk), final=False)
        else:
            text = chunk
        self._buffer += text
        out = []
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            out.append(self._process_line(line))
        return "".join(out)

    def _process_line(self, line: str) -> str:
        line = line.rstrip("\r")
        if not line.startswith("data:"):
            return ""
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            return ""
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            return ""
        return self._handle_chunk(obj)

    def finish(self) -> str:
        if self._finished:
            return ""
        self._finished = True
        out = []
        if not self._started:
            out.append(self.start())
        # 处理流末尾没有换行符的残留行（以及解码器里残留的字节）
        self._buffer += self._decoder.decode(b"", final=True)
        if self._buffer.strip():
            out.append(self._process_line(self._buffer))
        self._buffer = ""
        # 关闭所有已打开的块（按开启顺序）
        for index in self._open_blocks:
            out.append(_sse("content_block_stop", {"type": "content_block_stop", "index": index}))
        self._open_blocks = []
        prompt_tokens = self._usage.get("prompt_tokens", 0) or 0
        completion_tokens = self._usage.get("completion_tokens", 0) or 0
        out.append(_sse("message_delta", {
            "type": "message_delta",
            "delta": {
                "stop_reason": map_stop_reason(self._finish_reason),
                "stop_sequence": None,
            },
            "usage": {"input_tokens": prompt_tokens, "output_tokens": completion_tokens},
        }))
        out.append(_sse("message_stop", {"type": "message_stop"}))
        return "".join(out)
