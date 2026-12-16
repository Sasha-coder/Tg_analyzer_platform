"""
Графики вкладки «Визуализация»: чистые функции без обращения к базе.
render() возвращает PNG-байты: «all» — все четыре графика на одной картинке (как было раньше),
«days», «places», «senders», «hours» — каждый график отдельно (крупнее и читабельнее).
"""
import io

from matplotlib.figure import Figure

from core import config

BG_DARK = "#1A222E"
TEXT_DARK = "#C9D3E3"
TITLE_DARK = "#E6EAF2"
EDGE_DARK = "#44546C"
ACCENT = "#0E7C86"
IMPORTANT = "crimson"
PEAK = "#E3A02F"


def short_date(day: str) -> str:
    return f"{day[8:10]}.{day[5:7]}"


def kpi(by_day, places, senders, by_hour: dict, short) -> dict:
    """
    Ключевые цифры периода для карточек и подписи в Telegram. Списки приходят в порядке «по убыванию»
    """
    total = sum(row[1] for row in by_day)
    important = sum(row[2] or 0 for row in by_day)
    peak_day = max(by_day, key=lambda row: row[1]) if by_day else None
    peak_hour = max(by_hour, key=by_hour.get) if by_hour else None
    return {
        "total": total,
        "important": important,
        "important_pct": round(100 * important / total) if total else 0,
        "peak_day": {"day": peak_day[0], "count": peak_day[1]} if peak_day else None,
        "peak_hour": {"hour": peak_hour, "count": by_hour[peak_hour]} if peak_hour is not None else None,
        "top_place": {"name": short(places[0][0] or config.UNKNOWN_CHAT, config.PLACE_WIDTH),
                      "count": places[0][1]} if places else None,
        "top_sender": {"name": short(senders[0][0] or config.UNKNOWN_SENDER, config.NAME_WIDTH),
                       "count": senders[0][2]} if senders else None,
    }


def _empty(ax, text="Нет данных за период"):
    ax.text(0.5, 0.5, text, ha="center", va="center", transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])


def draw_days(ax, by_day, days):
    if not by_day:
        return _empty(ax)
    labels = [short_date(row[0]) for row in by_day]
    totals = [row[1] for row in by_day]
    ax.plot(labels, totals, marker="o", color=ACCENT, label="все")
    ax.plot(labels, [row[2] or 0 for row in by_day], marker="o", color=IMPORTANT, label="важные")
    top = max(range(len(totals)), key=totals.__getitem__)
    ax.scatter([labels[top]], [totals[top]], s=140, color=PEAK, zorder=5, label="пик")
    ax.annotate(str(totals[top]), (labels[top], totals[top]), textcoords="offset points", xytext=(0, 9), ha="center")
    ax.set_title(f"Сообщения по дням ({days} дн.)")
    step = max(1, len(labels) // 15)
    ax.set_xticks(range(0, len(labels), step))
    ax.set_xticklabels(labels[::step])
    ax.tick_params(axis="x", rotation=70, labelsize=8)
    ax.legend()


def _bars(ax, names, totals, important, title):
    if not names:
        return _empty(ax)
    # Имена разных участников могут совпадать. Каждому нужна отдельная строка.
    positions = range(len(names))
    ax.barh(positions, totals, color=ACCENT, label="все")
    ax.barh(positions, important, color=IMPORTANT, label="важные")
    ax.set_yticks(positions, names)
    for index, value in enumerate(totals):
        ax.text(value, index, f" {value}", va="center", fontsize=8)
    ax.set_title(title)
    ax.legend(loc="lower right")


def draw_places(ax, places):
    """places — в порядке «по возрастанию», чтобы самый активный был сверху"""
    _bars(ax, [row[0] or config.UNKNOWN_CHAT for row in places], [row[1] for row in places], [row[2] or 0 for row in places],
          "Темы и чаты")


def draw_senders(ax, senders):
    _bars(ax, [row[0] or config.UNKNOWN_SENDER for row in senders], [row[2] for row in senders], [row[3] or 0 for row in senders],
          "Самые активные участники")


def draw_hours(ax, by_hour):
    values = [by_hour.get(hour, 0) for hour in range(24)]
    colors = [ACCENT] * 24
    if any(values):
        colors[values.index(max(values))] = PEAK
    ax.bar(range(24), values, color=colors)
    ax.set_xticks(range(24))
    ax.set_title("Активность по часам")


def _style(fig, axes, dark):
    if not dark:
        return
    fig.patch.set_facecolor(BG_DARK)
    for ax in axes:
        ax.set_facecolor(BG_DARK)
        ax.tick_params(colors=TEXT_DARK)
        ax.title.set_color(TITLE_DARK)
        for spine in ax.spines.values():
            spine.set_color(EDGE_DARK)
        legend = ax.get_legend()
        if legend:
            legend.get_frame().set_facecolor(BG_DARK)
            legend.get_frame().set_edgecolor(EDGE_DARK)
            for label in legend.get_texts():
                label.set_color(TITLE_DARK)


def _png(fig) -> bytes:
    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", facecolor=fig.get_facecolor())
    return buffer.getvalue()


def render(by_day, places_asc, senders_asc, by_hour: dict, days: int, dark: bool = False) -> dict:
    painters = {
        "days": lambda ax: draw_days(ax, by_day, days),
        "places": lambda ax: draw_places(ax, places_asc),
        "senders": lambda ax: draw_senders(ax, senders_asc),
        "hours": lambda ax: draw_hours(ax, by_hour),
    }
    result = {}
    fig = Figure(figsize=(14, 9), dpi=100)
    axes = list(fig.subplots(2, 2).flatten())
    for ax, paint in zip(axes, painters.values(), strict=True):
        paint(ax)
    _style(fig, axes, dark)
    result["all"] = _png(fig)
    for name, paint in painters.items():
        fig = Figure(figsize=(9, 4.8), dpi=100)
        ax = fig.subplots()
        paint(ax)
        _style(fig, [ax], dark)
        result[name] = _png(fig)
    return result
