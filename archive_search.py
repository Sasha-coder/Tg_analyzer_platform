"""Локальный подбор сообщений для ответа по архиву текущего аккаунта."""
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from math import log


STOP = set("""как что кто мне где когда какой какие какая какое какого каких чем чего чему кого кому кем
был была было были будет будут это для или про под него его тут там меня наш они еще уже можно нужно
есть надо этом этой этого все весь расскажи покажи найди скажи пожалуйста чат чате переписке сообщения
сообщениях писал писала пишет написала написал говорили говорил сказала сказал знаешь нас если
такой туда тебя ней ним нее тогда этому дату ли по на во от вы до об мы за о со из не то да
но так ну ты он ее бы ни же их им при без через между этим""".split())
ALIASES = (
    "дедлайн срок сдать сдача deadline",
    "встреча созвон митинг звонок созвонимся zoom",
    "релиз запуск запускаем выпуск выкатить деплой",
    "дз домашнее домашка задание",
    "экз экзамен",
    "тз техзадание требования",
    "презентация слайды",
    "платеж оплата оплатить счет заплатить стоимость цена",
    "ссылка http https адрес",
    "решили договорились согласовали утвердили",
    "перенос перенесли сдвинули отложили",
    "документ файл материалы",
    "питон python пайтон",
)
MONTHS = "янв фев мар апр май июн июл авг сен окт ноя дек".split()
WORD = re.compile(r"[а-яa-z0-9]+")
GENERAL = re.compile(r"что (?:важного|нового|обсуждал|произошло|пропустил)|новости|сводк|итоги|о ч[её]м говор")
AUTHOR = re.compile(r"\b(?:я|мои|моих|мо[её]|мной|моя)\b", re.I)


def words(text):
    return {w for w in WORD.findall(text.lower().replace("ё", "е"))
            if w not in STOP and (len(w) >= 2 or w.isdigit())}


def stem(word):
    if word.isdigit():
        return word
    return word[:4]


GROUPS = [{stem(w) for w in group.split()} for group in ALIASES]


def query_weights(question, previous, expanded):
    weights = {}
    for text, weight in ((previous, 0.45), (expanded, 0.75), (question, 1.0)):
        for word in words(text):
            root = stem(word)
            weights[root] = max(weight, weights.get(root, 0))
            for group in GROUPS:
                if root in group:
                    for alt in group:
                        weights[alt] = max(weight * 0.7, weights.get(alt, 0))
    return weights


def target_dates(question):
    """Даты публикаций повышают релевантность, но не исключают упоминания дат в тексте."""
    text = question.lower()
    today = date.today()
    result = set()
    for word, delta in (("сегодня", 0), ("вчера", 1), ("позавчера", 2)):
        if re.search(rf"\b{word}\b", text):
            result.add((today - timedelta(days=delta)).isoformat())
    if "за неделю" in text or "последние 7 дней" in text:
        result.update((today - timedelta(days=n)).isoformat() for n in range(7))
    result.update(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text))
    pattern = (r"(?<![\d-])\b(\d{1,2})(?:[./-](\d{1,2})|"
               r"\s+(янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)[а-я]*)(?:[./ -](\d{4}|\d{2}))?\b")
    for day, month, name, year in re.findall(pattern, text):
        month = int(month) if month else MONTHS.index("май" if name == "мая" else name) + 1
        prefix = "20" + year if len(year) == 2 else year
        result.add(f"{prefix}-{month:02}-{int(day):02}")
    return result


def search(radar, question, previous="", *, expanded="", exclude=()):
    weights = query_weights(question, previous, expanded)
    roots = set(weights)
    exact = words(question)
    dates = target_dates(question)
    broad = not dates and GENERAL.search(question.lower())
    mine = AUTHOR.search(question)
    hits, frequency = [], Counter()
    by_id, replies, neighbors = {}, defaultdict(list), defaultdict(list)
    with closing(sqlite3.connect(radar.db_path)) as db:
        cursor = db.execute("""SELECT chat_id, topic, chat_name, date, text, sender, is_mine, message_id, reply_to
                            FROM messages WHERE owner_id=? AND trim(text) <> '' ORDER BY date DESC,id DESC""",
                            (radar.owner_id,))
        for chat, topic, name, stamp, body, sender, own, mid, parent in cursor:
            key = (chat, topic)
            label = " / ".join(filter(None, (name, topic))) or "Чат"
            if own or sender:
                label += " · " + ("Я" if own else sender)
            tokens = words(body)
            matched = roots.intersection(stem(w) for w in tokens)
            meta = roots.intersection(stem(w) for w in words(label))
            frequency.update(matched | meta)
            idx = len(hits)
            if mid is not None:
                by_id[key, mid] = idx
            if parent is not None:
                replies[key, parent].append(idx)
            neighbors[key, stamp[:10]].append(idx)
            hits.append((key, stamp, label, body, matched, meta, exact & tokens, own, mid, parent))

    for root in weights:
        weights[root] *= 1 + log((1 + len(hits)) / (1 + frequency[root]))
    scores = []
    for _, stamp, _, body, matched, meta, literal, own, _, _ in hits:
        score = sum(weights[w] for w in matched) + sum(weights[w] for w in meta)
        score += len(literal) * 1.5
        if stamp[:10] in dates or stamp[4:10] in dates:
            score += 12
        if mine and own:
            score += 5
        if broad:
            score += 2 if len(body) >= 70 else 0.5
        scores.append(score)

    ranked = scores.copy()
    for i, (key, _, _, _, _, _, _, _, mid, parent) in enumerate(hits):
        if not scores[i]:
            continue
        if (key, parent) in by_id:
            target = by_id[key, parent]
            ranked[target] = max(ranked[target], scores[i] * 0.9)
        for reply in replies.get((key, mid), ()):
            ranked[reply] = max(ranked[reply], scores[i] * 0.95)
    # Соседи помогают, если человек ответил без кнопки «Ответить».
    for indices in neighbors.values():
        for newer, older in zip(indices, indices[1:], strict=False):
            ranked[newer] = max(ranked[newer], scores[older] * 0.65)
            ranked[older] = max(ranked[older], scores[newer] * 0.45)

    chosen, budget = [], 21000
    seen = set(exclude)
    for index in sorted(range(len(hits)), key=ranked.__getitem__, reverse=True):
        if len(chosen) >= 60 or budget < 150 or not ranked[index]:
            break
        _, stamp, label, body, matched, _, literal, *_ = hits[index]
        size = min(2400, budget)
        lower = body.lower().replace("ё", "е")
        # Центрируем фрагмент на самом специфичном слове, а не на первом совпадении.
        term = max(literal | matched, key=lambda w: (weights[stem(w)], len(w), w), default="")
        pos = lower.find(term)
        start = min(max(0, pos - size // 3), max(0, len(body) - size))
        excerpt = body[start:start + size]
        identity = (stamp, label, excerpt)
        if identity in seen:
            continue
        seen.add(identity)
        budget -= len(excerpt) + len(label) + 35
        chosen.append((stamp, label, excerpt, body))
    return chosen
