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


def setup_text(device: Device, url: str | None, host: str | None = None) -> str:
    """The steps for one kind of device: short, one action a line. `host` is the code's name for
    Android's Private DNS (none while the server has no such names: the Intra app then)."""
    if device is Device.IPHONE:
        first = "1. Нажмите на файл выше" if url else "1. «Мои ссылки» → «Настроить» → «iPhone, iPad» — придёт файл. Нажмите на него"
        return (
            "<b>iPhone, iPad</b>\n"
            f"{first} → «Поделиться» → «Сохранить в Файлы».\n"
            "2. Откройте файл в «Файлах» → «Разрешить».\n"
            "3. Настройки → «Профиль загружен» → Установить.\n\n"
            "Удалить: Настройки → Основные → VPN и управление устройством."
        )
    if device is Device.MAC:
        first = "1. Откройте файл выше" if url else "1. «Мои ссылки» → «Настроить» → «Mac» — придёт файл. Откройте его"
        return (
            "<b>Mac</b>\n"
            f"{first}.\n"
            "2. Системные настройки → Конфиденциальность и безопасность → Профили → Установить."
        )
    if device is Device.ANDROID:
        if host or not url:
            name = f"<pre>{escape(host, quote=False)}</pre>" if host else "<i>имя из «Мои ссылки»</i>\n"
            return (
                "<b>Android</b> — без приложений\n"
                f"1. Скопируйте имя:\n{name}"
                "2. Настройки → Сеть и интернет → Частный DNS.\n"
                "3. «Имя хоста провайдера» → вставьте → Сохранить.\n\n"
                "Samsung: Настройки → Подключения → Другие настройки → Частный DNS."
            )
        return (
            "<b>Android</b>\n"
            "1. Установите приложение Intra.\n"
            "2. Настройки → Выбрать DNS-сервер → Свой URL → вставьте:\n"
            f"{_paste(url)}"
            "3. Включить."
        )
    if device is Device.COMPUTER:
        return (
            "<b>Компьютер</b> — в браузере\n"
            "1. Скопируйте ссылку:\n"
            f"{_paste(url)}"
            "2. <b>Chrome, Edge</b>: Настройки → Конфиденциальность → Безопасный DNS → Другой → вставьте.\n"
            "    <b>Firefox</b>: Настройки → Приватность → DNS через HTTPS → Максимальная защита → Свой → вставьте.\n\n"
            "Mac: лучше профиль — он для всех программ."
        )
    return (
        "<b>Роутер</b> — сразу весь дом\n\n"
        "<b>Keenetic</b>: Интернет-фильтры → Серверы DNS → Добавить → DNS-over-HTTPS → вставьте:\n"
        f"{_paste(url)}"
        "Затем в подключении к интернету включите «Игнорировать DNS провайдера».\n\n"
        "<b>MikroTik</b> (RouterOS 7) — вставьте в Terminal:\n"
        + _command(url, "/tool fetch url=https://curl.se/ca/cacert.pem\n"
                        "/certificate import file-name=cacert.pem passphrase=\"\"\n"
                        "/ip dhcp-client set [find] use-peer-dns=no\n"
                        f"/ip dns set servers={BOOTSTRAP_DNS} use-doh-server=LINK verify-doh-cert=yes allow-remote-requests=yes\n"
                        "/ip dns cache flush")
        + "\n<b>OpenWrt</b> — вставьте по SSH:\n"
        + _command(url, "opkg update && opkg install https-dns-proxy\n"
                        "while uci -q delete https-dns-proxy.@https-dns-proxy[1]; do :; done\n"
                        "uci set https-dns-proxy.@https-dns-proxy[0].resolver_url='LINK'\n"
                        f"uci set https-dns-proxy.@https-dns-proxy[0].bootstrap_dns='{BOOTSTRAP_DNS},{BOOTSTRAP_DNS_SECOND}'\n"
                        "uci commit https-dns-proxy && /etc/init.d/https-dns-proxy restart")
        + "\nTP-Link, ASUS и другие ссылку не принимают — настройте устройства по одному.\n"
        "В браузерах выключите «Безопасный DNS»: иначе они идут мимо роутера."
    )
