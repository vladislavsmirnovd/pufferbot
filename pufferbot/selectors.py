"""ВСЕ CSS/DOM-селекторы и DOM-признаки игры — только здесь (Конституция, ст. VI.1).

Значения — только из реальных логов и снапшотов разведки (Конституция, ст. VII.1);
источник и подробности — docs/GAME_NOTES.md (сессия S2, 2026-12-17).
None означает «не наблюдалось»: код, который использует такой селектор, должен
считать его неизвестным и ничего не делать.
"""

from __future__ import annotations

# Корень игры; атрибуты состояния ниже.
ROOT: str | None = "div.ds-root.pf-root"
ROOT_MODE_ATTR: str | None = "data-mode"    # lobby | round
ROOT_PHASE_ATTR: str | None = "data-phase"  # preview | answering | feedback

# Текст текущего вопроса (prompt) и метка категории (LOBBY / GET READY / CATEGORY N / GAME OVER).
QUESTION: str | None = "div.ds-card div.prompt"
CATEGORY_LABEL: str | None = "div.ds-prompt-count.pf-hud-label"

# Поле ввода ответа и кнопка отправки (отправка также по Enter).
ANSWER_INPUT: str | None = "div.ds-dock input.ds-input"
SUBMIT_BUTTON: str | None = "div.ds-dock button.ds-dive-btn"

# Места игроков. Поле ввода в чужой ход НЕ заблокировано.
# Мой ход = MY_TURN_PLACEHOLDER у поля ввода ИЛИ моё место с классом hold.
# Одного hold мало: после хлопка и новой категории фуга 4–6 с ни у кого не помечена hold, хотя ход уже назначен
# (снапшот 20261217-014444: placeholder «your puffer — type!», hold нет).
SEAT: str | None = "div.pf-seat"                # место игрока (пустые места — без имени)
MY_SEAT: str | None = "div.pf-seat.me"
MY_TURN: str | None = "div.pf-seat.me.hold"
MY_TURN_PLACEHOLDER: str | None = "your puffer — type!"
HOLDER_SEAT: str | None = "div.pf-seat.hold"
SEAT_NAME: str | None = "b.pf-name"
SEAT_SAY: str | None = "div.pf-say"          # реплика игрока у его места
SAY_ACCEPTED_CLASS: str | None = "ok"
SAY_REJECTED_CLASS: str | None = "bad"

# Отдельного списка уже названных ответов нет; принятые видны в SEAT_SAY с классом ok.
USED_ANSWERS: str | None = None

# Результат ответа.
ANSWER_REJECTED: str | None = "div.ds-reject"
# Причины отказа — подстроки текста ANSWER_REJECTED.
REJECT_NOT_FOUND_TEXT: str | None = "no echo"        # “cs”: no echo. keep going
REJECT_DUPLICATE_TEXT: str | None = "already said"   # “tennis”: already said (S3, снапшот 015254)
ANSWER_ACCEPTED: str | None = "div.pf-seat.me div.pf-say.ok"
ANSWER_TIER: str | None = "div.pf-seat-in div.pf-rise"  # PLANKTON, …

# Хлопок, статус, конец игры.
SEAT_HIT: str | None = "div.pf-seat.hit"
STATUS: str | None = "div.pf-status"
GAME_WINNER: str | None = "div.pf-winner"
ROUND_END: str | None = "div.ds-next-wrap.pf-round-end"

# Видимость комнаты (SPEC п. 7.4), aria-label у ROOM_PRIVACY:
#   публичная, я не хост (S2): "Room QGVV: public"
#   приватная, я хост   (S3): "Room JTMV: private. Make room public"
# Приватная глазами НЕ хоста не наблюдалась. Если там другой текст, регулярка не совпадёт
# и комната будет считаться публичной — безопасный исход (Конституция, ст. I.3).
ROOM_PRIVACY: str | None = "button.pf-room-privacy"
PRIVATE_ROOM_ARIA_RE: str | None = r"^Room [A-Z0-9]+: private\b"


def as_dict() -> dict[str, str | None]:
    """Селекторы для передачи в расширение: единственный источник — этот файл."""
    return {
        name: value
        for name, value in globals().items()
        if name.isupper() and (value is None or isinstance(value, str))
    }
