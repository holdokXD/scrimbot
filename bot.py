import html
import os
import threading
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer

import telebot
from telebot.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")

MAX_PLAYERS = 3
bot = telebot.TeleBot(TOKEN, parse_mode="HTML")


@dataclass
class Player:
    user_id: int
    mention: str


@dataclass
class Lobby:
    lobby_id: str
    phrase: str
    key: str
    creator_id: int
    max_players: int = MAX_PLAYERS
    players: list[Player] = field(default_factory=list)

    @property
    def is_full(self) -> bool:
        return len(self.players) >= self.max_players

    def has_player(self, user_id: int) -> bool:
        return any(p.user_id == user_id for p in self.players)

    def remove_player(self, user_id: int) -> bool:
        for i, player in enumerate(self.players):
            if player.user_id == user_id:
                self.players.pop(i)
                return True
        return False


lobbies: dict[int, dict[str, Lobby]] = {}


def format_mention(user: User) -> str:
    if user.username:
        return f"@{user.username}"
    safe_name = html.escape(user.first_name or "Игрок")
    return f'<a href="tg://user?id={user.id}">{safe_name}</a>'


def render_lobby(lobby: Lobby) -> str:
    safe_phrase = html.escape(lobby.phrase)
    count = len(lobby.players)
    header = (
        f"<b>КОМАНДА СОБРАНА · {safe_phrase}</b> ✅"
        if lobby.is_full
        else f"<b>ИЩЕТСЯ КОМАНДА · {safe_phrase}</b>"
    )

    slots = []
    for i in range(lobby.max_players):
        if i < count:
            slots.append(f"▪ {i + 1}. {lobby.players[i].mention}")
        else:
            slots.append(f"▫ {i + 1}. <i>Свободно</i>")

    roster = "\n".join(slots)
    footer = f"Состав: <b>{count} / {lobby.max_players}</b>"
    return f"{header}\n<blockquote>{roster}</blockquote>\n{footer}"


def render_active_games(chat_lobbies: dict[str, Lobby]) -> str:
    if not chat_lobbies:
        return "<b>Сейчас нет активных игр</b> ❌"

    blocks = []
    for lobby in chat_lobbies.values():
        safe_phrase = html.escape(lobby.phrase)
        count = len(lobby.players)
        mentions = " ".join(p.mention for p in lobby.players)
        blocks.append(
            f'<blockquote><b>{safe_phrase}</b> · <b>{count}/{lobby.max_players}</b> ✅\n'
            f"{mentions}</blockquote>"
        )
    return "<b>АКТИВНЫЕ ИГРЫ</b>\n\n" + "\n".join(blocks)


def lobby_keyboard(lobby_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup()
    kb.row(
        InlineKeyboardButton("＋ Зайти / Выйти", callback_data=f"toggle|{lobby_id}"),
        InlineKeyboardButton("✕ Закрыть", callback_data=f"close|{lobby_id}"),
    )
    return kb


def notify_full_lobby(chat_id: int, lobby: Lobby) -> None:
    safe_phrase = html.escape(lobby.phrase)
    mentions = " ".join(p.mention for p in lobby.players)
    bot.send_message(
        chat_id,
        f"<b>Состав «{safe_phrase}» собран</b> ✅\n{mentions}",
    )


@bot.message_handler(content_types=["text"])
def on_text(message: Message) -> None:
    text = (message.text or "").strip()
    lower = text.lower()
    chat_id = message.chat.id

    if lower == "активные игры":
        bot.reply_to(message, render_active_games(lobbies.get(chat_id, {})))
        return

    if not lower.startswith("свободен"):
        return

    phrase = text[len("свободен"):].strip()
    if not phrase:
        bot.reply_to(
            message,
            "Укажи, куда ты свободен.\n<blockquote><code>свободен на скрим</code></blockquote>",
        )
        return

    key = phrase.lower()
    chat_lobbies = lobbies.setdefault(chat_id, {})
    existing = next((g for g in chat_lobbies.values() if g.key == key), None)
    user = message.from_user
    player = Player(user_id=user.id, mention=format_mention(user))

    if existing:
        if existing.has_player(user.id):
            bot.reply_to(message, "Ты уже в этом сборе.")
            return
        if existing.is_full:
            safe_phrase = html.escape(existing.phrase)
            bot.reply_to(message, f"Команда «{safe_phrase}» уже собрана ({existing.max_players}/{existing.max_players}).")
            return

        existing.players.append(player)
        bot.send_message(
            chat_id,
            render_lobby(existing),
            reply_markup=lobby_keyboard(existing.lobby_id),
        )
        if existing.is_full:
            notify_full_lobby(chat_id, existing)
        return

    lobby_id = uuid.uuid4().hex[:8]
    lobby = Lobby(
        lobby_id=lobby_id,
        phrase=phrase,
        key=key,
        creator_id=user.id,
        players=[player],
    )
    chat_lobbies[lobby_id] = lobby
    bot.send_message(
        chat_id,
        render_lobby(lobby),
        reply_markup=lobby_keyboard(lobby_id),
    )


@bot.callback_query_handler(func=lambda call: True)
def on_callback(call: CallbackQuery) -> None:
    if not call.data or "|" not in call.data:
        return

    action, lobby_id = call.data.split("|", 1)
    chat_id = call.message.chat.id
    chat_lobbies = lobbies.get(chat_id, {})
    lobby = chat_lobbies.get(lobby_id)

    if not lobby:
        bot.answer_callback_query(call.id, "Сбор уже закрыт.")
        try:
            bot.edit_message_reply_markup(chat_id, call.message.message_id, reply_markup=None)
        except Exception:
            pass
        return

    user = call.from_user
    safe_phrase = html.escape(lobby.phrase)

    if action == "toggle":
        if lobby.remove_player(user.id):
            if not lobby.players:
                del chat_lobbies[lobby_id]
                bot.edit_message_text(
                    f"<s><b>{safe_phrase}</b></s> · Сбор отменён ❌",
                    chat_id,
                    call.message.message_id,
                )
                bot.answer_callback_query(call.id, "Ты вышел, сбор отменён.")
                return
            bot.answer_callback_query(call.id, "Ты вышел из сбора.")
        else:
            if lobby.is_full:
                bot.answer_callback_query(call.id, "Мест больше нет.", show_alert=True)
                return
            lobby.players.append(Player(user_id=user.id, mention=format_mention(user)))
            bot.answer_callback_query(call.id, "Ты в составе.")
            if lobby.is_full:
                notify_full_lobby(chat_id, lobby)

        bot.edit_message_text(
            render_lobby(lobby),
            chat_id,
            call.message.message_id,
            reply_markup=lobby_keyboard(lobby_id),
        )

    elif action == "close":
        del chat_lobbies[lobby_id]
        bot.edit_message_text(
            f"<s><b>{safe_phrase}</b></s> · Сбор закрыт ❌",
            chat_id,
            call.message.message_id,
        )
        bot.answer_callback_query(call.id, "Сбор закрыт.")


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        pass


def start_health_server() -> None:
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    bot.infinity_polling(timeout=10, long_polling_timeout=5, skip_pending=True)
