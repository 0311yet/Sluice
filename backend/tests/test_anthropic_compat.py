"""Anthropic <-> OpenAI 协议转换单元测试"""
import json

from app.services.anthropic_compat import (
    AnthropicStreamConverter,
    anthropic_to_openai,
    extract_first_user_text,
    openai_to_anthropic,
)


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = block.strip().split("\n")
        event = lines[0].split("event: ", 1)[1]
        data = json.loads(lines[1].split("data: ", 1)[1])
        events.append((event, data))
    return events


def test_system_and_params_passthrough():
    body = {
        "model": "claude-test",
        "system": [{"type": "text", "text": "You are a pirate."}],
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 256,
        "temperature": 0.2,
        "top_p": 0.9,
        "stop_sequences": ["END"],
        "stream": True,
    }
    out = anthropic_to_openai(body)
    assert out["messages"][0] == {"role": "system", "content": "You are a pirate."}
    assert out["messages"][1] == {"role": "user", "content": "hi"}
    assert out["max_tokens"] == 256
    assert out["temperature"] == 0.2
    assert out["top_p"] == 0.9
    assert out["stop"] == ["END"]
    assert out["stream"] is True


def test_tools_and_tool_choice():
    body = {
        "model": "m",
        "messages": [{"role": "user", "content": "weather?"}],
        "tools": [
            {
                "name": "get_weather",
                "description": "Get weather",
                "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
            {"type": "web_search_20250305", "name": None},
        ],
        "tool_choice": {"type": "tool", "name": "get_weather"},
    }
    out = anthropic_to_openai(body)
    assert out["tools"] == [{
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get weather",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        },
    }]
    assert out["tool_choice"] == {"type": "function", "function": {"name": "get_weather"}}

    for anth, oa in (("auto", "auto"), ("any", "required"), ("none", "none")):
        body["tool_choice"] = {"type": anth}
        assert anthropic_to_openai(body)["tool_choice"] == oa


def test_tool_use_and_tool_result_roundtrip():
    body = {
        "model": "m",
        "messages": [
            {"role": "user", "content": "北京天气"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "我查一下。"},
                    {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "北京"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "晴 25度"}]},
                    {"type": "text", "text": "需要带伞吗？"},
                ],
            },
        ],
    }
    out = anthropic_to_openai(body)
    roles = [m["role"] for m in out["messages"]]
    assert roles == ["user", "assistant", "tool", "user"]

    assistant = out["messages"][1]
    assert assistant["content"] == "我查一下。"
    assert assistant["tool_calls"][0]["id"] == "toolu_1"
    assert assistant["tool_calls"][0]["function"]["name"] == "get_weather"
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"city": "北京"}

    tool_msg = out["messages"][2]
    assert tool_msg == {"role": "tool", "tool_call_id": "toolu_1", "content": "晴 25度"}
    assert out["messages"][3] == {"role": "user", "content": "需要带伞吗？"}


def test_image_block_conversion():
    body = {
        "model": "m",
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                {"type": "text", "text": "描述这张图"},
            ],
        }],
    }
    out = anthropic_to_openai(body)
    content = out["messages"][0]["content"]
    assert content == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        {"type": "text", "text": "描述这张图"},
    ]


def test_openai_to_anthropic_text_and_tool_calls():
    resp = {
        "choices": [{
            "message": {
                "content": "结果如下",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": "{\"city\": \"北京\"}"},
                }],
            },
            "finish_reason": "tool_calls",
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    out = openai_to_anthropic(resp, "claude-test", "abcdef123456")
    assert out["type"] == "message"
    assert out["id"] == "msg_abcdef12"
    assert out["stop_reason"] == "tool_use"
    assert out["content"][0] == {"type": "text", "text": "结果如下"}
    assert out["content"][1] == {
        "type": "tool_use", "id": "call_1", "name": "get_weather", "input": {"city": "北京"},
    }
    assert out["usage"] == {"input_tokens": 10, "output_tokens": 5}


def test_stream_converter_handles_split_chunks_and_event_order():
    chunks = [
        "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n\n",
        "data: {\"choices\":[{\"delta\":{\"content\":\"你好\"}}]}\n\n",
        "data: {\"choices\":[{\"delta\":{\"content\":\"，世界\"}}]}\n\n",
        "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":4}}\n\n",
        "data: [DONE]\n\n",
    ]
    raw = "".join(chunks).encode("utf-8")
    # 按 7 字节切片，强制把 SSE 行切碎跨 chunk
    pieces = [raw[i:i + 7] for i in range(0, len(raw), 7)]
    conv = AnthropicStreamConverter(model="claude-test", request_id="rid12345")
    out = conv.start()
    for piece in pieces:
        out += conv.feed(piece)
    out += conv.finish()
    assert conv.finish() == ""

    events = _parse_sse(out)
    names = [e for e, _ in events]
    assert names[0] == "message_start"
    assert names[-2:] == ["message_delta", "message_stop"]
    assert names.count("content_block_start") == 1
    assert names.count("content_block_stop") == 1
    assert names.count("message_stop") == 1

    start_msg = events[0][1]["message"]
    assert start_msg["model"] == "claude-test"
    assert start_msg["role"] == "assistant"

    text = "".join(
        d["delta"]["text"] for e, d in events
        if e == "content_block_delta" and d["delta"]["type"] == "text_delta"
    )
    assert text == "你好，世界"
    delta = [d for e, d in events if e == "message_delta"][0]
    assert delta["delta"]["stop_reason"] == "end_turn"
    assert delta["usage"] == {"input_tokens": 3, "output_tokens": 4}


def test_stream_converter_tool_calls():
    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": ""}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{\"city\":"}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "\"北京\"}"}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    conv = AnthropicStreamConverter(model="m", request_id="rid")
    out = conv.start()
    for c in chunks:
        out += conv.feed(f"data: {json.dumps(c)}\n\n")
    out += conv.finish()
    events = _parse_sse(out)
    starts = [d for e, d in events if e == "content_block_start"]
    assert starts[0]["content_block"]["type"] == "tool_use"
    assert starts[0]["content_block"]["id"] == "call_1"
    assert starts[0]["content_block"]["name"] == "get_weather"
    partial = "".join(
        d["delta"]["partial_json"] for e, d in events
        if e == "content_block_delta" and d["delta"]["type"] == "input_json_delta"
    )
    assert json.loads(partial) == {"city": "北京"}
    assert [d for e, d in events if e == "message_delta"][0]["delta"]["stop_reason"] == "tool_use"


def test_extract_first_user_text_both_formats():
    assert extract_first_user_text({"messages": [{"role": "user", "content": "hello"}]}) == "hello"
    anthropic_body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "你好 "}, {"type": "text", "text": "world"}]}]}
    assert extract_first_user_text(anthropic_body) == "你好 world"
    # 即使消息内容里出现路径字符串，也不会被误判成「Anthropic 请求」
    tricky = {"messages": [{"role": "user", "content": "/v1/messages 是什么"}]}
    assert extract_first_user_text(tricky) == "/v1/messages 是什么"
