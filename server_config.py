"""Discord identifiers and voice routing per server."""
from dataclasses import dataclass
import os


def read_id(name, values):
    value = values.get(name, "")
    if not value.isascii() or not value.isdigit() or not 0 < int(value) < 2**63:
        raise ValueError(f"Укажите корректный ID в {name}.")
    return int(value)


@dataclass(frozen=True)
class Settings:
    guild: int
    required: int
    verified: int
    moderator: int
    review: int
    main: int
    waiting: int | None
    reminder: int | None

    @classmethod
    def load(cls, values=None):
        values = os.environ if values is None else values
        mode = values.get("VERIFY_MODE", "self_join").strip()
        if mode not in ("self_join", "waiting_room"):
            raise ValueError("Укажите self_join или waiting_room в VERIFY_MODE.")
        cfg = cls(
            read_id("GUILD_ID", values), read_id("REQUIRED_ROLE_ID", values),
            read_id("VERIFIED_ROLE_ID", values), read_id("MODERATOR_ROLE_ID", values),
            read_id("MODERATION_CHANNEL_ID", values), read_id("MAIN_VOICE_CHANNEL_ID", values),
            read_id("WAITING_VOICE_CHANNEL_ID", values) if mode == "waiting_room" else None,
            read_id("REMINDER_VOICE_CHANNEL_ID", values) if values.get("REMINDER_VOICE_CHANNEL_ID") else None,
        )
        if len({cfg.guild, cfg.required, cfg.verified, cfg.moderator}) != 4:
            raise ValueError("Укажите три разные роли, исключая @everyone.")
        if cfg.waiting == cfg.main:
            raise ValueError("Укажите разные голосовые каналы.")
        return cfg
