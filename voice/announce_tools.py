"""
title: Announce tool calls
description: Has the model say in one sentence what it looks up before a tool runs. Used by the models it is switched on for, in any chat; in live calls the sentence is spoken.
version: 1.2
"""

import json
import re
from collections import OrderedDict

from pydantic import BaseModel, Field

RULE = """## Sentence for the user
Every tool call starts with `__labels__.running`: one short sentence to the user that is shown or spoken right now, before the tool runs. Write it in the language of the user's last message (English question, English sentence) and in the first person, the way a friend would bridge the wait, naming the actual subject of the question. Examples: "Let me look up who won the race.", "Ich schau mal, wann dein Zahnarzttermin ist." Word it differently each time. Never mention tools or searching for tools, and don't guess the result. At most 120 characters."""
RUNNING = re.compile(r'"__labels__"\s*:\s*\{\s*"running"\s*:\s*("(?:[^"\\]|\\.)+")')


class Filter:
    class Valves(BaseModel):
        rule: str = Field(default=RULE, description='Added to the system prompt: what the model is told about the sentence.')

    def __init__(self):
        self.valves = self.Valves()
        self.calls = OrderedDict()  # answer id: arguments of its first tool call so far, then None

    async def inlet(self, body: dict, __user__: dict = None) -> dict:
        """Leaves out the model's terminal for people who may not use it. Open WebUI would refuse their scheduled tasks."""
        machine = body.get('machine_id') or body.get('terminal_id')
        if machine and __user__:
            try:
                from open_webui.utils.machines import can_use_machine
            except ImportError:  # internal code that an update may move
                return body
            if not await can_use_machine(__user__, machine):
                return {k: v for k, v in body.items() if k not in ('machine_id', 'terminal_id')}
        return body

    def request(self, body: dict, __metadata__: dict = None, __message_id__: str = None) -> dict:
        """Makes the sentence a required part of every tool call. Asked for it in the system prompt, Qwen4 mostly forgot it."""
        metadata = __metadata__ or {}
        known = metadata.get('tools') or {}
        labels = {
            'type': 'object',
            'properties': {
                'running': {'type': 'string', 'description': 'Sentence for the user'},
                'completed': {'type': 'string', 'description': 'At most 4 words'},
            },
            'required': ['running', 'completed'],
            'additionalProperties': False,
        }
        tools = []
        for tool in body.get('tools') or []:
            function = tool.get('function') or {}
            schema = function.get('parameters') or {}
            entry = known.get(function.get('name'))
            if entry and function['name'] != 'call_tool' and schema.get('type', 'object') == 'object':
                # The parameter of Open WebUI's own option "tool call labels". It is taken out before the tool runs,
                # and the page shows the sentence on the running call.
                entry['display_labels'] = True
                properties = {k: v for k, v in (schema.get('properties') or {}).items() if k != '__labels__'}
                required = [k for k in schema.get('required') or [] if k != '__labels__']
                schema = {**schema, 'type': 'object', 'properties': {'__labels__': labels, **properties}, 'required': ['__labels__', *required]}
                tool = {**tool, 'function': {**function, 'parameters': schema}}
            tools.append(tool)
        if (metadata.get('features') or {}).get('voice') and __message_id__ not in self.calls:
            self.calls[__message_id__] = ''
            while len(self.calls) > 50:
                self.calls.popitem(last=False)
        if not tools:
            return body
        # Once here and not at every tool: with some 30 tools that would be thousands of tokens to read.
        messages = list(body.get('messages') or [])
        if messages and messages[0].get('role') == 'system' and isinstance(messages[0].get('content'), str):
            if self.valves.rule not in messages[0]['content']:
                messages[0] = {**messages[0], 'content': messages[0]['content'] + '\n\n' + self.valves.rule}
        else:
            messages.insert(0, {'role': 'system', 'content': self.valves.rule})
        return {**body, 'messages': messages, 'tools': tools}

    async def stream(self, event: dict, __message_id__: str = None, __event_emitter__=None) -> dict:
        if self.calls.get(__message_id__) is None:
            return event
        for choice in event.get('choices') or []:
            for call in (choice.get('delta') or {}).get('tool_calls') or []:
                self.calls[__message_id__] += (call.get('function') or {}).get('arguments') or ''
            found = RUNNING.search(self.calls[__message_id__])
            if found and __event_emitter__:
                self.calls[__message_id__] = None
                # During a call the browser passes on only finished answers, but also what was spoken so far.
                # voice-live finds the sentence there (voice/serve.py).
                speech = [{'item_id': 'announcement', 'transcript': json.loads(found[1]).strip()}]
                await __event_emitter__({'type': 'chat:message:voice', 'data': {'voice': {'speech': speech}}})
                break
        return event
