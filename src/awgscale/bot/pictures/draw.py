"""Step cards for the bot's setup instructions: a schematic screen, the field to touch in green.

    python3 src/awgscale/bot/pictures/draw.py src/awgscale/bot/pictures      (the SVGs)
    then, for each: cairosvg <name>.svg -o <name>.png -W 900 -H 600        (the PNGs the bot sends)
"""
import sys
from pathlib import Path

BG = "#0F172A"; CARD = "#192134"; MUTED = "#94A3B8"; LINE = "#2B3650"; GREEN = "#22C55E"; WHITE = "#FFFFFF"
FONT = "DejaVu Sans, sans-serif"
W, H = 900, 600


def svg(body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
            f'<rect width="{W}" height="{H}" fill="{BG}"/>{body}</svg>')


def text(x, y, t, size=22, fill=WHITE, weight=400, anchor="start"):
    return f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{t}</text>'


def badge(x, y, n):
    return f'<circle cx="{x}" cy="{y}" r="22" fill="{GREEN}"/>' + text(x, y + 8, str(n), 22, BG, 700, "middle")


def row(x, y, w, label, value="", hot=False, chevron=True):
    stroke = GREEN if hot else LINE
    fill = "#14301F" if hot else CARD
    out = f'<rect x="{x}" y="{y}" width="{w}" height="56" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="{3 if hot else 1}"/>'
    out += text(x + 20, y + 36, label, 21, WHITE, 600 if hot else 400)
    if value:
        out += text(x + w - 44, y + 36, value, 18, MUTED, 400, "end")
    if chevron:
        out += text(x + w - 20, y + 36, "›", 26, MUTED, 400, "end")
    return out


def phone(x, y, title, inner):
    return (f'<rect x="{x}" y="{y}" width="330" height="560" rx="44" fill="#0B1222" stroke="{LINE}" stroke-width="3"/>'
            f'<rect x="{x + 125}" y="{y + 16}" width="80" height="8" rx="4" fill="{LINE}"/>'
            + text(x + 24, y + 78, title, 26, WHITE, 700) + inner)


def caption(x, y, lines, size=23, step=86):
    out = ""
    for i, (n, t) in enumerate(lines):
        out += badge(x + 22, y + i * step, n) + text(x + 62, y + 8 + i * step, t, size, WHITE, 500)
    return out


cards = {}

# iPhone: Settings → Профиль загружен → Установить
cards["ios"] = svg(
    phone(40, 20, "Настройки",
          row(60, 120, 290, "Профиль загружен", hot=True) + badge(352, 120, 3)
          + row(60, 196, 290, "Авиарежим", chevron=False) + row(60, 262, 290, "Wi-Fi", "Дом") + row(60, 328, 290, "Bluetooth", "Вкл.")
          + f'<rect x="60" y="430" width="290" height="60" rx="14" fill="{GREEN}"/>' + text(205, 468, "Установить", 22, BG, 700, "middle"))
    + caption(410, 110, [(1, "Файл из бота → Поделиться"), (2, "Сохранить в Файлы → открыть"), (3, "Настройки → Профиль загружен"), (4, "Установить")], size=20)
)

# Android: Private DNS dialog
host = "ваше-имя-из-бота"
cards["android"] = svg(
    phone(40, 20, "Частный DNS",
          text(64, 140, "○  Отключено", 20, MUTED) + text(64, 190, "○  Автоматически", 20, MUTED)
          + text(64, 240, "◉  Имя хоста провайдера", 20, WHITE, 600)
          + f'<rect x="60" y="262" width="290" height="58" rx="10" fill="#14301F" stroke="{GREEN}" stroke-width="3"/>'
          + text(74, 299, host, 15, GREEN, 600) + badge(352, 262, 3)
          + f'<rect x="200" y="350" width="150" height="52" rx="26" fill="{GREEN}"/>' + text(275, 384, "Сохранить", 20, BG, 700, "middle"))
    + caption(430, 110, [(1, "Скопируйте имя из бота"), (2, "Настройки → Сеть и интернет"), (3, "Частный DNS → имя хоста"), (4, "Вставьте → Сохранить")])
)

# Mac: System Settings → Profiles → Install
cards["mac"] = svg(
    f'<rect x="40" y="40" width="820" height="520" rx="18" fill="#0B1222" stroke="{LINE}" stroke-width="3"/>'
    + "".join(f'<circle cx="{70 + i * 24}" cy="70" r="7" fill="{c}"/>' for i, c in enumerate(("#F87171", "#FBBF24", "#34D399")))
    + text(150, 77, "Системные настройки", 20, MUTED)
    + row(70, 110, 290, "Конфиденциальность", chevron=False) + row(70, 176, 290, "Профили", hot=True) + badge(362, 176, 2)
    + f'<rect x="390" y="110" width="440" height="190" rx="14" fill="{CARD}" stroke="{LINE}"/>'
    + text(414, 152, "Тут и там", 24, WHITE, 700) + text(414, 186, "Настройки DNS", 18, MUTED)
    + f'<rect x="640" y="226" width="166" height="52" rx="12" fill="{GREEN}"/>' + text(723, 260, "Установить", 20, BG, 700, "middle") + badge(800, 220, 3)
    + caption(90, 360, [(1, "Откройте файл из бота"), (2, "Конфиденциальность → Профили")])
    + caption(520, 360, [(3, "Установить")])
)

# Computer: browser secure DNS
cards["pc"] = svg(
    f'<rect x="40" y="40" width="820" height="520" rx="18" fill="#0B1222" stroke="{LINE}" stroke-width="3"/>'
    + f'<rect x="60" y="60" width="780" height="44" rx="22" fill="{CARD}"/>' + text(84, 90, "chrome://settings/security", 18, MUTED)
    + row(70, 130, 760, "Использовать безопасный DNS", chevron=False)
    + f'<rect x="760" y="146" width="52" height="26" rx="13" fill="{GREEN}"/><circle cx="799" cy="159" r="10" fill="{WHITE}"/>'
    + row(70, 200, 760, "Выбрать поставщика", "Другой", hot=True) + badge(832, 200, 2)
    + f'<rect x="70" y="272" width="760" height="58" rx="10" fill="#14301F" stroke="{GREEN}" stroke-width="3"/>'
    + text(90, 309, "https://…/dns-query/ваш-код", 19, GREEN, 600) + badge(832, 272, 3)
    + caption(90, 380, [(1, "Настройки → Конфиденциальность"), (2, "Безопасный DNS → Другой"), (3, "Вставьте ссылку")], step=62)
)

# Router: DNS-over-HTTPS server
cards["router"] = svg(
    f'<rect x="40" y="40" width="820" height="520" rx="18" fill="#0B1222" stroke="{LINE}" stroke-width="3"/>'
    + text(70, 92, "Интернет-фильтры · Серверы DNS", 22, WHITE, 700)
    + row(70, 120, 360, "Тип", "DNS-over-HTTPS", hot=False) + badge(432, 120, 2)
    + f'<rect x="70" y="196" width="760" height="58" rx="10" fill="#14301F" stroke="{GREEN}" stroke-width="3"/>'
    + text(90, 233, "https://…/dns-query/ваш-код", 19, GREEN, 600) + badge(832, 196, 3)
    + row(70, 276, 760, "Игнорировать DNS провайдера", chevron=False)
    + f'<rect x="760" y="292" width="52" height="26" rx="13" fill="{GREEN}"/><circle cx="799" cy="305" r="10" fill="{WHITE}"/>' + badge(832, 276, 4)
    + caption(90, 390, [(1, "Серверы DNS → Добавить"), (2, "Тип: DNS-over-HTTPS")]) + caption(520, 390, [(3, "Вставьте ссылку"), (4, "Без DNS провайдера")])
)

if __name__ == "__main__":
    out = Path(sys.argv[1])
    for name, content in cards.items():
        (out / f"{name}.svg").write_text(content)
    print(len(cards))
