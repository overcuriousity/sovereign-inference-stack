"""
title: Voice call answers
description: Makes answers short and quick when the question was spoken in a live voice call. Other chats are not affected.
version: 1.2
"""

import logging

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

INSTRUCTION = """This question was spoken in a live voice call and your answer is read aloud.
Answer in the user's language, in one to three short sentences. Start with the result.
If the user asks for more details or for the complete answer, give all of it in short spoken sentences. Never refer to the chat or to a text on the screen.
Use plain text without Markdown, lists, links, source references or emojis. Write numbers as digits and units as words, for example "8 Grad".
Before you use a date such as "today" or "tomorrow", look up the current date.
Say that something is done only after the tool has confirmed it."""


class Filter:
    class Valves(BaseModel):
        instruction: str = Field(default=INSTRUCTION, description='Added to the question during calls.')
        thinking: str = Field(default='low', description='Highest thinking during calls: low, high or xhigh. "Off" in the chat stays off. Empty keeps the chat setting.')

    def __init__(self):
        self.valves = self.Valves()

    async def is_spoken(self, metadata: dict) -> bool:
        # Open WebUI marks messages spoken in a live call with meta.voice.call_id. The browser sends the mark
        # with the request; some apps only save it in the chat before it sends the request.
        message = metadata.get('user_message') or {}
        voice = (message.get('meta') or {}).get('voice')
        chat_id = metadata.get('chat_id') or ''
        message_id = metadata.get('user_message_id') or message.get('id')
        if not voice and message_id and chat_id and not chat_id.startswith(('local:', 'channel:')):
            try:
                from open_webui.models.chats import Chats

                saved = await Chats.get_message_by_id_and_message_id(chat_id, message_id) or {}
                voice = (saved.get('meta') or {}).get('voice')
            except Exception:
                log.exception('Could not read whether the message was spoken')
        return isinstance(voice, dict) and bool(voice.get('call_id'))

    async def inlet(self, body: dict, __metadata__: dict = None) -> dict:
        if not await self.is_spoken(__metadata__ or {}):
            return body
        # Only models with a thinking setting send reasoning_effort. "Off" is the user's choice and stays.
        if self.valves.thinking and body.get('reasoning_effort') not in (None, 'off'):
            body['reasoning_effort'] = self.valves.thinking
        if self.valves.instruction and (body.get('features') or {}).get('voice'):
            # Open WebUI would put its own voice prompt before the system prompt. The model server would then
            # read the whole chat again whenever the user changes between writing and calling. This is a copy,
            # because other filters look at the original.
            body['features'] = {**body['features'], 'voice': False}
        return body

    async def request(self, body: dict, __metadata__: dict = None) -> dict:
        instruction = self.valves.instruction
        if not instruction or not await self.is_spoken(__metadata__ or {}):
            return body
        messages = body.get('messages') or []
        users = [i for i, m in enumerate(messages) if m.get('role') == 'user']
        # This also runs after every tool call, when the question has the instruction already.
        if not users or any(instruction in self.text(messages[i]) for i in users):
            return body
        message = messages[users[-1]]
        content = message.get('content')
        if isinstance(content, list):
            content = [*content, {'type': 'text', 'text': instruction}]
        else:
            content = f'{content or ""}\n\n{instruction}'
        # New objects, so that nothing of this is saved in the chat.
        messages = list(messages)
        messages[users[-1]] = {**message, 'content': content}
        return {**body, 'messages': messages}

    @staticmethod
    def text(message: dict) -> str:
        content = message.get('content')
        if isinstance(content, list):
            return '\n'.join(p.get('text') or '' for p in content if isinstance(p, dict))
        return content or ''
