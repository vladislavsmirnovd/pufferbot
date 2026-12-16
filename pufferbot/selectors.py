"""ВСЕ CSS/DOM-селекторы и DOM-признаки игры — только здесь (Конституция, ст. VI.1).

Заполняется по итогам Фазы 0 строго по реальным логам и снапшотам
(Конституция, ст. VII.1). Пока разведка не проведена, значения не заданы:
код, который их использует, должен считать None «неизвестно» и ничего не делать.
Источник каждого селектора указывается в docs/GAME_NOTES.md.
"""

from __future__ import annotations

# Текст текущего вопроса (prompt).
QUESTION: str | None = None
# Поле ввода ответа.
ANSWER_INPUT: str | None = None
# Кнопка отправки, если ответ отправляется не по Enter.
SUBMIT_BUTTON: str | None = None
# Признак «фуга у меня» / мой ход.
MY_TURN: str | None = None
# Список ответов, уже названных в раунде.
USED_ANSWERS: str | None = None
# Сообщения «принято» / «не принято».
ANSWER_ACCEPTED: str | None = None
ANSWER_REJECTED: str | None = None
# Признак приватной комнаты по коду (SPEC п. 7.4). None => комната считается публичной.
PRIVATE_ROOM: str | None = None


def as_dict() -> dict[str, str | None]:
    """Селекторы для передачи в расширение: единственный источник — этот файл."""
    return {
        name: value
        for name, value in globals().items()
        if name.isupper() and (value is None or isinstance(value, str))
    }
