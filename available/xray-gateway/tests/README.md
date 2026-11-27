# Проверка Xray Gateway

## Без изменений firewall хоста

Из корня репозитория. `test-host.sh` создаёт изолированные Linux user/network
namespace. Требуются `unshare`, `ip`, `nft`, `ping`, Python, `curl` и `openssl`.
Сценарий проверяет симметричный SNAT, LAN DNAT с исходным адресом клиента,
IPv6 и блокировку обхода через второй интерфейс. С `XRAY_TEST_BIN` он также
проверяет реальный TUN на синтетическом WS/TLS-сервере, HTTPS от двух
клиентов, UDP/53, остановку сервера и шлюза, и нулевой счётчик прямого WAN
трафика. Без переменной эта часть пропускается.

```sh
PYTHONDONTWRITEBYTECODE=1 \
PYTHONPATH=available/xray-subscription-manager/src:available/xray-client \
python3 -m unittest discover -s available/xray-subscription-manager/tests -v

docker compose -p xray-build-check -f available/xray-gateway/compose.yaml build
sh available/xray-gateway/tests/startup.sh

XRAY_TEST_BIN=/абсолютный/путь/к/xray sh available/xray-client/networking/test-host.sh
```

`startup.sh` создаёт временные контейнеры с `--network none`, публикует
первый и второй синтетические профили через код менеджера и проверяет, что
после записи второго PID и хеш `active.json` не изменились. После ручного
`docker restart` должен быть загружен второй профиль. Скрипт не требует
доступа к реальной подписке, подключения к bridge или установки host-правил.

## Docker с реальным VPN на отдельном стенде

Не запускайте этот сценарий на production. Подготовьте отдельную VM или
Docker-хост, примените [установку защиты](../../xray-client/README.md)
и настройте подписку по [инструкции](../README.md). Запустите именно
тестовый проект (из `available/xray-gateway/`):

```sh
docker compose -p xray-gateway-lab up -d --build --wait
# Замените адрес ниже известным внешним IPv4 тестового VPN.
XRAY_DISPOSABLE_LAB=yes EXPECTED_VPN_IP=203.0.113.10 sh tests/smoke.sh
```

Проба сравнивает внешний IP двух независимых Compose-проектов, хоста и
обычного контейнера. Она проверяет собственные IP/namespace, публикацию
портов, Docker DNS, внешние TCP и UDP/53, отсутствие внешнего IPv6,
затем останавливает **тестовый** шлюз и проверяет, что LAN/служебный
DNS доступны, прямой интернет отсутствует, а при возврате шлюза процессы
клиентов не сменились. Для проверки с другого компьютера LAN укажите
`LAB_BIND_IP` на адрес VM и во время теста откройте `18080`/`18081` из LAN;
по умолчанию эти порты доступны только с loopback стенда.

Одновременно запустите захват на WAN стенда. При штатной работе и
остановленном Xray не должно быть прямых пакетов к тестовым целям.
Настройте bootstrap DNS Xray **отличным от** `LAB_DNS_IPV4` (по умолчанию
`9.9.9.9`), иначе его собственные разрешённые запросы затруднят сравнение.
Обычный контрольный контейнер и хост намеренно обращаются к `1.1.1.1`;
захватывайте их HTTPS отдельно или запускайте отдельную проверку только
из VPN-клиента.

```sh
WAN_IF=eth0 # замените именем внешнего интерфейса стенда
sudo tcpdump -ni "$WAN_IF" 'dst host 9.9.9.9 and (udp port 53 or tcp port 53)'
sudo nft list table inet xray_vpn
```

Перед production-миграцией также проверьте восстановление systemd-правил
после перезагрузки VM и регрессию LAN/NAS/reverse proxy на ваших подсетях.
Проверьте совместимость реального ответа подписки локально, не публикуя его.
Для Jellyfin UDP discovery и DLNA нужен реальный клиент в LAN: публикация
UDP-порта не проверяет прохождение broadcast/multicast через Docker.
