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
   [отдельный проект](../xray-client/README.md#статическая-конфигурация-и-клиентские-проекты).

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

Обновление версии Xray — вручную: изменить закреплённый тег в Dockerfile,
проверить профиль и стенд, затем выполнить `docker compose up -d --build`.

## Данные и откат

| Каталог | Доступ |
| --- | --- |
| `xray_data/config` | Менеджер пишет `desired.json`; Xray читает |
| `xray_data/subscription` | Только менеджер: кеш, список и состояние |
| `xray_data/runtime` | Только Xray: `active.json`, `last-good.json` |
| `xray_data/secrets` | Только менеджер, на чтение |

Эти данные не входят в Restic/Rclone проекта. Если нужен бэкап, храните его
зашифрованным, отдельно от бэкапов приложений, и проверьте владельцев и
права после восстановления. Не удаляйте сеть и защиту, пока старые или
новые тестовые приложения зависят от `xray-vpn`. Откат хоста описан в
[инструкции клиента](../xray-client/README.md#диагностика-и-снятие-защиты).
