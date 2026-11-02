from __future__ import annotations

from app.channels.base import ChannelReplySender, IncomingTextMessage, OutgoingText
from app.channels.feishu.commands import handle_command
from app.db.session import Database
from app.repositories.processed_events import claim_event, release_event
from app.repositories.users import upsert_feishu_user


class FeishuMessageHandler:
    def __init__(self, *, database: Database, sender: ChannelReplySender) -> None:
        self._database = database
        self._sender = sender

    def handle(self, message: IncomingTextMessage) -> None:
        with self._database.session() as session:
            if not claim_event(session, message.event_id):
                return

        try:
            with self._database.session() as session:
                upsert_feishu_user(
                    session,
                    open_id=message.sender_open_id,
                    chat_id=message.chat_id,
                )
            content = handle_command(message.text)
            if isinstance(content, OutgoingText):
                self._sender.reply_text(message.message_id, content.text)
            else:
                self._sender.reply_card(message.message_id, content.card)
        except Exception:
            with self._database.session() as session:
                release_event(session, message.event_id)
            raise
