"""HF23: strict, non-executing validation of OpenAI native tool-call responses.

AIM OS does not synthesize or execute a tool call based on model prose.  The
llama.cpp PEG-native parser is model/template dependent, so errors must be
reported precisely rather than masquerading as successful completions.
"""
from __future__ import annotations
import json
import re

PEG_NATIVE_MARKERS = (
    'the model produced output that does not match the expected peg-native format',
    'common_chat_peg_parse: unparsed peg-native output',
    'failed to parse input at pos',
)

class ToolResponseError(ValueError):
    pass


def is_peg_native_error(value):
    """Recognize known llama.cpp parser failures; don't match arbitrary 500s."""
    raw = str(value or '').lower()
    return any(marker in raw for marker in PEG_NATIVE_MARKERS)


def options_for_backend(options):
    """Avoid activating tool grammar if the client explicitly disabled tools."""
    cleaned = dict(options or {})
    if cleaned.get('tool_choice') == 'none' or not cleaned.get('tools'):
        for key in ('tools', 'tool_choice', 'parallel_tool_calls'):
            cleaned.pop(key, None)
    return cleaned


def upstream_error(status, body, tools=None):
    """Return (HTTP status, safe error text); never leak model output/traces."""
    value=str(body or '')
    if value.startswith(('AIM_TOOL_FORMAT_INVALID:', 'AIM_CHAT_FORMAT_INVALID:')):
        return 422, value[:1400]
    if is_peg_native_error(body):
        if tools:
            return 422, ('AIM_TOOL_FORMAT_INVALID: llama.cpp could not parse this model\'s '
                         'native tool-call output. This is a model/chat-template compatibility '
                         'failure, not an AIM OS worker reservation failure. Choose a '
                         'tool-capable model and compatible template, or disable tools for '
                         'this conversation. AIM OS did not execute any tool call.')
        return 422, ('AIM_CHAT_FORMAT_INVALID: llama.cpp rejected the model output under '
                     'its PEG-native chat template. Verify the GGUF chat template and '
                     'llama.cpp build. AIM OS did not execute any tool call.')
    return int(status) if isinstance(status,int) else 502, str(body or '')[:1800]


def _advertised_names(tools):
    names=set()
    for tool in tools or []:
        if isinstance(tool,dict) and isinstance(tool.get('function'),dict):
            name=tool['function'].get('name')
            if isinstance(name,str) and name:
                names.add(name)
    return names


_APPARENT_FUNCTION = re.compile(r'^\s*([a-zA-Z_][a-zA-Z0-9_.-]{0,127})\s*\(\s*(?:properties|arguments|parameters|params)\s*=',re.I)


def validate_completion(response, tools=None, tool_choice=None):
    """Fail closed on malformed tool output. Never guess missing function args.

    A regular answer without tools remains valid. On a tool-enabled request, a
    bare function-call-looking string is NOT an OpenAI tool_call and must not be
    reported as successful tool execution. Tool names must be advertised.
    """
    if not isinstance(response,dict):
        raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: inference did not return an OpenAI completion object')
    choices=response.get('choices')
    if not isinstance(choices,list) or not choices:
        raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: inference did not return any completion choices')
    allowed=_advertised_names(tools)
    for choice in choices:
        if not isinstance(choice,dict) or not isinstance(choice.get('message'),dict):
            raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: invalid assistant message')
        message=choice['message']; calls=message.get('tool_calls') or []
        if not isinstance(calls,list):
            raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: tool_calls must be a list')
        if choice.get('finish_reason')=='tool_calls' and not calls:
            raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: model ended with tool_calls but did not supply structured calls')
        ids=set()
        for call in calls:
            if not isinstance(call,dict) or call.get('type')!='function':
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: unsupported tool-call format')
            id=call.get('id')
            if not isinstance(id,str) or not id or id in ids:
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: missing or duplicated tool-call ID')
            ids.add(id)
            fn=call.get('function') or {}
            if not isinstance(fn,dict) or fn.get('name') not in allowed:
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: model selected a tool not advertised for this request')
            arguments=fn.get('arguments')
            if not isinstance(arguments,str):
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: tool-call arguments must be a JSON string')
            try:parsed=json.loads(arguments)
            except (ValueError,TypeError):
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: tool-call arguments contain invalid JSON') from None
            if not isinstance(parsed,dict):
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: tool-call arguments must be a JSON object')
        content=message.get('content')
        if allowed and isinstance(content,str) and not calls:
            m=_APPARENT_FUNCTION.match(content)
            if m and m.group(1) in allowed:
                raise ToolResponseError('AIM_TOOL_FORMAT_INVALID: model generated a tool invocation as plain text '
                                        'rather than an OpenAI tool_calls object. Choose a tool-capable model; '
                                        'the text was not executed.')
    return response
