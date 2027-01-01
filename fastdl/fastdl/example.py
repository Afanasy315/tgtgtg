"""Пример подключения FastDL к своему коду.

Из папки с pyproject.toml установите пакет командой python -m pip install .
Дальше можно запускать из любой папки.

    python -m fastdl.example                             # только показать настройки
    python -m fastdl.example --config routes.local.toml  # прочитать свой профиль
    python -m fastdl.example --download                  # скачать речевую запись NASA
"""

import argparse

from fastdl import FastDL, FastDLError


def main():
    parser = argparse.ArgumentParser(description="Пример использования FastDL")
    parser.add_argument("--config", help="путь к файлу TOML с маршрутами")
    parser.add_argument("--download", action="store_true", help="сохранить запись NASA")
    args = parser.parse_args()

    # 1. Для своего бота достаточно client = FastDL(). При отсутствии настроек
    # используется сеть компьютера. Запускать VPN для этого не требуется.
    try:
        client = FastDL(config=args.config, output="downloads")

        # 2. Если нужна разная сеть, сначала включите VPN или запустите прокси.
        # В своём коде можно заменить строку выше одним из вариантов ниже.
        # "ru" означает VK и Яндекс Музыку. "other" включает RuTube и остальные сервисы.
        #
        # Российский сервер с уже работающим локальным прокси для группы other
        # client = FastDL(routes={"other": "socks5h://127.0.0.1:1080"})
        #
        # Зарубежный сервер с доступом к российскому прокси только для группы ru
        # client = FastDL(routes={"ru": "http://127.0.0.1:3128"})
        #
        # 127.0.0.1 означает этот же сервер. Замените адрес и порт на свои.
        # В Linux можно указать имена уже поднятых интерфейсов из ip -brief link
        # client = FastDL(routes={"ru": "interface:eth0", "other": "interface:wg0"})

        # 3. route_for показывает выбор программы без обращения к сайту.
        # Для проверки доступности страницы по сети используйте client.check(url).
        url = "https://soundcloud.com/nasa/apollo-11-we-have-a-lift-off"
        print("VK Видео →", client.route_for("https://vkvideo.ru/"))
        print("SoundCloud →", client.route_for(url))

        # 4. Флаг --download нужен только этому примеру. В приложении вызывайте client.download(url).
        # Замените url ссылкой на свою запись. Для обработки медиа нужен FFmpeg.
        if args.download:
            saved = client.download(url)
            print("Файл на диске →", saved.path)
    except FastDLError as error:
        # В боте здесь можно вернуть понятное сообщение пользователю.
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
