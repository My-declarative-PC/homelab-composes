# Xray Gateway

Один Compose-проект с двумя сервисами: `xray-client` пропускает трафик
приложений через VLESS, `xray-subscription-manager` напрямую получает подписку
и подготавливает профиль. Интерфейс между сервисами — только `desired.json`.
При недоступном VPN менеджер продолжает получать подписку. Его запись на
диске не меняет активный Xray и не инициирует перезапуск или переключение.

## Первый запуск

1. Подготовьте `xray-vpn`, маршрутизацию и Kill Switch по инструкции
   [Xray Client](../xray-client/README.md#однократная-подготовка-хоста).
2. Из `available/xray-gateway/` скопируйте `template.env` в `.env` с правами
   `0600`. При необходимости выставьте свои `PUID` и `PGID`. Создайте
   каталоги данных. Пример для `1000:1000`:

   ```sh
   install -m 0600 template.env .env
   install -d -m 0700 xray_data
   sudo install -d -m 0750 -o 1000 -g 1000 xray_data/config
   sudo install -d -m 0700 -o 1000 -g 1000 xray_data/subscription xray_data/secrets
   sudo install -d -m 0700 -o root -g root xray_data/runtime
   sudo install -m 0600 -o 1000 -g 1000 /dev/null xray_data/secrets/subscription-url
   ```

   Заполните `xray_data/secrets/subscription-url` локально одной HTTPS-ссылкой,
   сохранив права и владельца. Не помещайте ссылку в командную строку или
   Git. Если используете `VPN_SUBSCRIPTION_URL` в `.env`, уберите из неё
   `VPN_SUBSCRIPTION_URL_FILE`. Каталог `secrets` всё равно нужен для bind mount.
   [Параметры подписки и фильтра](../xray-subscription-manager/README.md).
3. Запустите проект:

   ```sh
   docker compose config --quiet
   docker compose up -d --build
   docker compose ps
   docker compose logs xray-subscription-manager
   ```

   Если Xray стартовал первым, он ждёт валидный профиль. До готовности
   шлюза интернет для VPN-приложений закрыт; локальный доступ не зависит
   от подписки. Для Xray со статическим JSON без подписки используйте
   [тот же Compose с запуском только `xray-client`](../xray-client/README.md#статическая-конфигурация-и-клиентские-проекты).

## Миграция с AmneziaWG

Переходят `jellyfin`, `audiobookshelf` и `rsstt`. Сначала проверьте работу
шлюза и Kill Switch. Затем в каталоге **каждого** проекта,
с его прежним Compose project name:

1. Убедитесь, что LAN, NAS и используемый reverse proxy входят в `local_ipv4`
   или подключены через разрешённую локальную Docker-сеть. Проверьте
   `docker compose config --quiet`.
2. В окно обслуживания остановите только старый контейнер приложения
   `${CONTAINER_NAME}_main` и его старый клиент `${CONTAINER_NAME}_vpn_aza`
   по их фактическим именам из `docker ps`. Это освободит прежние порты.
3. Запустите `docker compose up -d --no-deps <сервис>` с именем из списка
   выше. Для `rsstt` также обновите контейнер бэкапа командой
   `docker compose up -d --no-deps backup_restic__rsstt`, чтобы применить
   исключение старого профиля. Остальные контейнеры пересоздавать не нужно.
4. Проверьте LAN-доступ, загрузку внешних метаданных или RSS, затем
   повторите проверку LAN при выключенном шлюзе. Jellyfin discovery и DLNA
   проверяются с реального LAN-клиента. Старый остановленный контейнер
   AmneziaWG можно удалить отдельно после проверки; не удаляйте его профиль
   и постоянные данные, пока нужен откат.

Обычный `qbittorrent` остаётся без VPN; `qbittorrent_vpn` и его sidecar больше
не объявлены в Compose. Если их прежние контейнеры остались запущенными,
остановите их по конкретным именам отдельно, не затрагивая обычный экземпляр.
В RSS-to-Telegram каталог `amneziawg` исключён из новых бэкапов. Старые
снимки этим не меняются: если в них содержались действующие профили,
проверьте доступ к снимкам и при необходимости отзовите ключи.

## Подключение другого Compose-проекта

Сохраните порты и обычный namespace приложения. После подготовки хоста
добавьте в его Compose (замените `app` на имя сервиса):

```yaml
services:
  app:
    networks:
      xray-vpn:
        gw_priority: 100
    dns:
      - ${VPN_APP_DNS:-1.1.1.1}
    cap_drop: [NET_RAW]
    sysctls:
      net.ipv6.conf.all.disable_ipv6: "1"
      net.ipv6.conf.default.disable_ipv6: "1"

networks:
  xray-vpn:
    external: true
```

Дополнительные сети с egress разрешены только при предварительной регистрации
фиксированного адреса приложения в `secondary_ipv4`. Внешний DNS приложения
идёт через VPN; [локальный DNS, IPv6 и LAN](../xray-client/README.md) требуют
соблюдения описанной там политики. После изменений пересоздайте только
подключаемое приложение, а затем проверьте LAN, внешний IP и счётчики firewall
при работающем и остановленном шлюзе.

## Применение профиля и обновление образов

```sh
docker compose restart xray-client
```

Перезапускать приложения не требуется. Пока активный VPN-сервер недоступен,
их интернет-трафик блокируется. `unhealthy` — диагностика, не команда
на перезапуск; Autoheal и Watchtower отключены. Применение нового профиля
происходит только при следующем запуске (включая штатную перезагрузку хоста).
Не используйте `hctl restart` для смены профиля: он останавливает весь проект.

Обновление версии Xray — вручную: изменить закреплённые тег и digest в
Dockerfile, проверить совместимость профиля, затем выполнить
`docker compose up -d --build`.

Шлюзу нужен VLESS-узел с публичным IPv4 (или именем, разрешаемым в такой
адрес). IPv6-узлы, XHTTP с отдельным `downloadSettings` и подписки, которые
требуют привязки к Happ, этой конфигурацией не поддерживаются.

## Данные и откат

| Каталог | Доступ |
| --- | --- |
| `xray_data/config` | Менеджер пишет `desired.json`; Xray читает |
| `xray_data/subscription` | Только менеджер: кеш, список и состояние |
| `xray_data/runtime` | Только Xray: `active.json`, `last-good.json` |
| `xray_data/secrets` | Только менеджер, на чтение |

Эти данные не входят в Restic/Rclone проекта. Если нужен бэкап, храните его
зашифрованным, отдельно от бэкапов приложений, и проверьте владельцев и
права после восстановления. Не удаляйте сеть и защиту, пока приложения
зависят от `xray-vpn`. Откат хоста описан в
[инструкции клиента](../xray-client/README.md#диагностика-и-снятие-защиты).

Если нужно вернуть приложение на AmneziaWG, восстановите его **прежний
Compose и общий шаблон** из состояния до миграции (`3142a1d`). Из корня
репозитория, не затрагивая рабочие Compose и данные:

```sh
git archive 3142a1d available/amneziawg-client | tar -x --keep-old-files
for app in jellyfin audiobookshelf rsstt; do
  (set -C; git show "3142a1d:available/$app/compose.yaml" > "available/$app/compose.awg.yaml")
done
```

Проверьте, что старый профиль всё ещё по своему пути. В каждом откатываемом
проекте остановите только новое приложение и запустите старый Compose
командой `docker compose -f compose.awg.yaml up -d <сервис>`, сохраняя прежние
`.env`, project name и рабочий каталог. Это пересоздаст приложение с его
VPN-sidecar, не переключая его на прямой интернет. Сначала подтвердите LAN
и работу старого VPN; только затем снимайте защиту Xray, если она больше
никем не используется. `qbittorrent_vpn` не возвращается при таком откате.
