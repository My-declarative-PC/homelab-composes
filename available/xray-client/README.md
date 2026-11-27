# Xray Client

Один прозрачный шлюз для независимых Compose-проектов. `xray-compose-base.yaml`
подключается через `extends`; `static.compose.yaml` запускает шлюз без менеджера
подписок. Образ берёт официальный Xray-core `26.11.9` и добавляет утилиты
сетевой инициализации. `latest`, Docker Socket, `privileged`, открытые прокси и
API не используются.

## Сетевое решение

```text
клиент → Docker bridge → хост (маркировка + отдельная таблица)
       → Xray (TUN → VLESS) → VPN-сервер
```

Хост маркирует внешний IPv4 TCP/UDP с `xray-vpn` после Docker DNAT. Транзит
к Xray проходит обратно через тот же bridge и получает SNAT на адрес хоста,
чтобы ответ Xray тоже прошёл через хост и восстановился conntrack. Пакеты к
разрешённым LAN-подсетям, включая ответы на входящие соединения, не маркируются.
ICMP redirects на этом bridge блокируются, а `rp_filter` только для него
переводится в `loose` для ответов из TUN. Default route хоста не меняется.

Docker bridge или `gw_priority` сами по себе не назначают Xray следующим узлом.
Рассматривались также TPROXY (потребовались бы прозрачный listener и
маршрутизация к нему) и tun2socks (ещё один сетевой компонент). Нативный Linux
TUN использует отдельную таблицу только внутри namespace шлюза: трафик к
VPN-серверу не должен попасть обратно в TUN. ICMP через VPN не поддерживается.

Фильтр хоста независим от шлюза и от policy route: внешний пакет должен
иметь метку и фактический next hop Xray, иначе он отбрасывается. На случай
потери маршрута таблица содержит `unreachable default`. В namespace шлюза
транзит, не выходящий в TUN, также блокируется. На старте правила защиты
должны появиться **до** запуска защищаемых контейнеров. Не удаляйте таблицу
`inet xray_vpn` при перезагрузке стороннего firewall.

## Однократная подготовка хоста

Требуются rootful Docker Engine на Linux с обычными bridge/NAT, Compose с
`interface_name` (2.36+), systemd, nftables, iproute2, Python 3 и доступный
`/dev/net/tun`. Проверьте SELinux/AppArmor в журнале, если недоступен TUN:
не отключайте политику глобально. Используется маска `0x08000000`, таблица
`219` и приоритет `21900`; они не должны быть заняты на хосте. У сетевого
файрвола Docker должна оставаться разрешённой связь внутри `xray-vpn` (ICC).

Из `available/xray-client/`, на хосте, где пользователь разрешил установку:

```sh
sudo install -d -m 0750 /etc/xray-vpn
sudo install -m 0644 networking/host.py /etc/xray-vpn/host.py
sudo install -m 0600 networking/host.json.example /etc/xray-vpn/host.json
sudoedit /etc/xray-vpn/host.json
sudo install -m 0644 networking/xray-vpn-*.service /etc/systemd/system/
sudo install -D -m 0644 networking/docker-xray-vpn.conf \
  /etc/systemd/system/docker.service.d/xray-vpn.conf
sudo systemctl daemon-reload
sudo systemctl start xray-vpn-protect.service
sudo python3 /etc/xray-vpn/host.py create
```

Замените пример `192.168.10.0/24` на свои LAN CIDR в `local_ipv4`, либо оставьте
пустой список, если прямой доступ нужен только в самой `xray-vpn`.
Проверьте отсутствие пересечений Docker/LAN. При изменении bridge-адресов
также задайте `VPN_GATEWAY_ADDRESS` и `VPN_BRIDGE_GATEWAY` в Compose.
Встроенный `xray-vpn-route.service` восстанавливает маршрут после запуска
Docker; `xray-vpn-protect.service` устанавливает фильтр раньше него. Если
сеть удалили и создали вновь вручную, повторите `host.py create` до запуска
приложений. Правила не заменяют отдельную политику доступа к публикуемым
портам: сохраняйте существующие ограничения на стороне LAN/firewall.

## Статическая конфигурация и клиентские проекты

Создайте `xray_data/config/` с правом чтения для группы `PGID` (по умолчанию
1000), скопируйте туда `desired.json` с правами `0640` и той же группой.
Создайте `xray_data/runtime/` с владельцем root и правами `0700`. Монты
разделены; входной каталог монтируется read-only. Конфигурация должна
содержать один VLESS outbound с XHTTP+REALITY или WS+TLS; поддерживаются
`vnext` с одним пользователем и плоские `settings`. `inbounds`, `routing`,
`api`, `sockopt`, сертификаты/файлы и отдельный XHTTP `downloadSettings`
не импортируются; для TLS включены системные CA. Xray 26.11.9 поддерживает
WS, но помечает его устаревшим. На старте формируется отдельный `active.json`; только
после HTTPS-проверки через TUN сохраняется `last-good.json`. Повреждённая или
ещё не появившаяся конфигурация не открывает прямой выход. При наличии
проверенного снимка он может использоваться на старте; отказ сервера не
переключает профиль работающего Xray.

```sh
docker compose -f static.compose.yaml config --quiet
docker compose -f static.compose.yaml up -d --build
docker compose -f static.compose.yaml restart xray-client
```

Клиентам нужны внешняя сеть `xray-vpn` с наибольшим `gw_priority`, явный `dns`
(например, `1.1.1.1`, который пойдёт через TUN), `cap_drop: [NET_RAW]` и
`net.ipv6.conf.all.disable_ipv6=1`, `net.ipv6.conf.default.disable_ipv6=1`.
Никаких capabilities для настройки маршрутов не нужно. Оставляйте `dns`
явным: иначе `127.0.0.11` может воспользоваться хостовыми резолверами. Docker
service discovery работает в подключённых сетях. Для статических LAN-имён
используйте `extra_hosts`; для динамических — один доверенный split-DNS
в `local_dns_ipv4`, не отправляющий публичные запросы напрямую. Внешний DNS
не должен иметь резервного маршрута к обычному LAN-резолверу. Для Xray
отдельно задаётся `VPN_BOOTSTRAP_DNS` (публичный IPv4).

Дополнительные сети — явно локальные без внешнего маршрута либо обычные
bridge-сети с заранее выделенными IPv4 клиента в `secondary_ipv4`. Добавьте
их в фильтр **до** подключения клиента; прямой WAN egress с этих адресов
заблокирован даже если изменится приоритет шлюза. Не поддерживаются
самовольное подключение дополнительных egress-сетей, `macvlan`, общий с
хостом namespace или выдача приложениям `NET_ADMIN`/`NET_RAW`. Разрешённые
LAN-сервисы считаются доверенными; не включайте в исключения локальные
прокси, через которые приложения могут выйти в интернет напрямую.

## Диагностика и снятие защиты

`sh networking/test-host.sh` проверяет симметричный транзит, LAN и Kill Switch
в изолированных namespace, не меняя firewall хоста. Добавьте переменную
`XRAY_TEST_BIN=/абсолютный/путь/к/xray`, чтобы проверить настоящие TCP и UDP
через TUN и синтетический локальный VLESS/WS/TLS-сервер (нужен `openssl`).
На стенде дополнительно проверьте HTTPS и DNS из приложения, обрыв при
остановке шлюза и счётчики
`sudo nft list table inet xray_vpn`. Сам healthcheck Xray маршрутизацию
клиента не доказывает и перезапусков не инициирует.

Чтобы снять защиту, сначала остановите или переведите защищённые приложения
на прежнюю VPN-инфраструктуру, затем остановите шлюз и удалите пустую сеть
`xray-vpn`. Уберите drop-in Docker и две службы, выполните
`systemctl daemon-reload` и запустите `/usr/bin/python3 /etc/xray-vpn/host.py remove`
от root. Установщик не очищает чужие таблицы. Не удаляйте `xray_data/`, если
может понадобиться восстановление.
