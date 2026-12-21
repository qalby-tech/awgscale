"""How a buyer sets a device up: the steps for each kind of device, with the buyer's own link put
in where it is to be pasted (a <pre> block, which Telegram copies with one tap). Without a link
(the general instruction) the place says where the link is found."""
from __future__ import annotations

from enum import StrEnum
from html import escape


class Device(StrEnum):
    IPHONE = "ios"
    MAC = "mac"
    ANDROID = "android"
    COMPUTER = "pc"
    ROUTER = "router"


DEVICE_BUTTONS = {
    Device.IPHONE: "iPhone, iPad",
    Device.MAC: "Mac",
    Device.ANDROID: "Android",
    Device.COMPUTER: "Компьютер",
    Device.ROUTER: "Роутер",
}
# the devices whose setup is the profile the bot sends as a file
PROFILE_DEVICES = (Device.IPHONE, Device.MAC)
NO_LINK = "ваша ссылка из «Мои ссылки»"
# the resolver a router asks only to find the address of the DoH server itself
BOOTSTRAP_DNS = "77.88.8.8"
BOOTSTRAP_DNS_SECOND = "77.88.8.1"


def _paste(url: str | None) -> str:
    """The link as a block to copy, or where to find it."""
    return f"<pre>{escape(url, quote=False)}</pre>" if url else f"<i>{NO_LINK}</i>\n"


def _command(url: str | None, command: str) -> str:
    """Commands to copy whole; without a link they show where it goes."""
    return "<pre>" + escape(command.replace("LINK", url or "ВАША_ССЫЛКА"), quote=False) + "</pre>"


def setup_text(device: Device, url: str | None) -> str:
    if device is Device.IPHONE:
        first = "1. Откройте файл профиля выше" if url else "1. «Мои ссылки» → «Настроить» → «iPhone, iPad»: бот пришлёт файл профиля"
        return (
            "<b>iPhone, iPad</b>\n"
            f"{first} → «Сохранить в Файлы» → откройте его в «Файлах».\n"
            "2. Настройки → «Профиль загружен» → Установить.\n"
            "3. Если не заработало: Настройки → Основные → VPN и управление устройством → DNS → Тут и там.\n\n"
            "Удалить: Настройки → Основные → VPN и управление устройством → профиль → Удалить."
        )
    if device is Device.MAC:
        first = "1. Откройте файл профиля выше" if url else "1. «Мои ссылки» → «Настроить» → «Mac»: бот пришлёт файл профиля, откройте его"
        return (
            "<b>Mac</b>\n"
            f"{first}.\n"
            "2. Системные настройки → Конфиденциальность и безопасность → Профили → «Тут и там» → Установить."
        )
    if device is Device.ANDROID:
        return (
            "<b>Android</b>\n"
            "Встроенный «Частный DNS» ссылку не принимает — нужно приложение.\n\n"
            "<b>Для всего телефона</b>: приложение Intra → Настройки → Выбрать DNS-сервер → Свой URL → вставьте:\n"
            f"{_paste(url)}"
            "→ Включить.\n\n"
            "<b>Только Chrome</b>: Настройки → Конфиденциальность и безопасность → Безопасный DNS → Выбрать поставщика → вставьте ту же ссылку."
        )
    if device is Device.COMPUTER:
        return (
            "<b>Компьютер</b> — в браузере\n"
            "<b>Chrome, Edge</b>: Настройки → Конфиденциальность и безопасность → Безопасность → Использовать безопасный DNS → "
            "Выбрать поставщика → Другой → вставьте:\n"
            f"{_paste(url)}"
            "<b>Firefox</b>: Настройки → Приватность и защита → DNS через HTTPS → Максимальная защита → Свой → та же ссылка.\n"
            "<b>Mac</b>: лучше профиль — он для всех программ."
        )
    return (
        "<b>Роутер</b> — сразу для всех устройств дома\n\n"
        "<b>Keenetic</b>: Сетевые правила → Интернет-фильтры → Серверы DNS → Добавить сервер → DNS-over-HTTPS → вставьте:\n"
        f"{_paste(url)}"
        "Затем: Интернет → ваше подключение → «Игнорировать DNSv4 интернет-провайдера». Или в командной строке (my.keenetic.net/a):\n"
        + _command(url, "dns-proxy https upstream LINK dnsm\nsystem configuration save")
        + "\n<b>MikroTik</b> (RouterOS 7), в Terminal:\n"
        + _command(url, "/tool fetch url=https://curl.se/ca/cacert.pem\n"
                        "/certificate import file-name=cacert.pem passphrase=\"\"\n"
                        "/ip dhcp-client set [find] use-peer-dns=no\n"
                        f"/ip dns set servers={BOOTSTRAP_DNS} use-doh-server=LINK verify-doh-cert=yes allow-remote-requests=yes\n"
                        "/ip dns cache flush")
        + "\n<b>OpenWrt</b>, по SSH:\n"
        + _command(url, "opkg update && opkg install https-dns-proxy\n"
                        "while uci -q delete https-dns-proxy.@https-dns-proxy[1]; do :; done\n"
                        "uci set https-dns-proxy.@https-dns-proxy[0].resolver_url='LINK'\n"
                        f"uci set https-dns-proxy.@https-dns-proxy[0].bootstrap_dns='{BOOTSTRAP_DNS},{BOOTSTRAP_DNS_SECOND}'\n"
                        "uci commit https-dns-proxy && /etc/init.d/https-dns-proxy restart")
        + "\nОбычные роутеры (TP-Link, ASUS и другие) ссылку DoH не принимают — настройте устройства по отдельности.\n"
        "В браузерах выключите свой «Безопасный DNS», иначе они идут мимо роутера."
    )
