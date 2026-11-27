"""Periodic subscription worker. The filesystem is its only output."""

import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from parser import digest, parse
from profile import MAX_BYTES, publish, read_json, sanitize
from selector import endpoint, inventory, profile_filter, select
from subscription import FetchError, fetch, headers, source

LOG = logging.getLogger("subscription")


def load(path, default, limit=MAX_BYTES):
    try:
        value = read_json(path, limit)
        return value if type(value) is type(default) else default
    except (OSError, ValueError, RecursionError):
        return default


def safe_label(profile, url, request_headers):
    name = profile["name"]
    parsed = urlsplit(url)
    secrets = set(re.split(r"[/&=]", unquote(parsed.path)))
    secrets.update(value for _, value in parse_qsl(parsed.query))
    settings = profile["outbound"]["settings"]
    secrets.update(
        settings[key]
        for key in ("id", "address", "encryption")
        if settings.get(key) not in (None, "none")
    )
    for key, value in request_headers.items():
        if key.lower() in {"x-api-key", "authorization"}:
            secrets.add(value.split()[-1])
    if (
        not name
        or len(name) > 72
        or re.search(r"[:@?=%]|[0-9a-f]{8}-[0-9a-f]{4}-|[\w_-]{24}", name, re.I)
        or any(
            len(secret) >= 4 and secret.casefold() in name.casefold()
            for secret in secrets
        )
    ):
        return "<скрыто>"
    return name


class Manager:
    def __init__(
        self,
        url,
        request_headers,
        pattern="",
        config_dir="/config",
        subscription_dir="/subscription",
        retrieve=fetch,
    ):
        self.url, self.headers = url, request_headers
        self.allowed = profile_filter(pattern)
        self.desired = Path(config_dir) / "desired.json"
        data = Path(subscription_dir)
        self.cache = data / "cache.json"
        self.servers = data / "servers.json"
        self.state = data / "state.json"
        self.retrieve = retrieve

    def cached_profiles(self):
        profiles = []
        for record in load(self.cache, [], limit=8 * MAX_BYTES):
            try:
                outbound = sanitize(record["outbound"])
                if not isinstance(record["name"], str) or record["sha256"] != digest(
                    outbound
                ):
                    continue
                profiles.append(
                    {
                        "outbound": outbound,
                        "name": record["name"],
                        "sha256": record["sha256"],
                    }
                )
            except (KeyError, TypeError, ValueError, RecursionError):
                continue
        return profiles

    def previous(self, cached):
        try:
            old_outbound = sanitize(read_json(self.desired)["outbounds"][0])
            checksum = digest(old_outbound)
        except (OSError, KeyError, IndexError, TypeError, ValueError, RecursionError):
            return None
        selected = load(self.state, {}).get("selected")
        if (
            isinstance(selected, dict)
            and selected.get("sha256") == checksum
            and isinstance(selected.get("name"), str)
        ):
            name = selected["name"]
        else:
            name = next((p["name"] for p in cached if p["sha256"] == checksum), "")
        settings = old_outbound["settings"]
        return {
            "sha256": checksum,
            "name": name,
            "endpoint": [settings["address"], settings["port"]],
        }

    def make_desired(self, profile):
        name = safe_label(profile, self.url, self.headers)
        # No metadata in desired.json: a reordered or renamed profile does not
        # modify the startup configuration if its actual settings are unchanged.
        if publish(self.desired, {"outbounds": [profile["outbound"]]}, 0o640):
            LOG.info(
                "Профиль %s подготовлен; будет применён при следующем запуске Xray",
                name,
            )
        else:
            LOG.info("Выбран профиль %s; параметры не изменились", name)
        return {
            "name": profile["name"],
            "sha256": profile["sha256"],
            "endpoint": list(endpoint(profile)),
        }

    def update(self):
        cached = self.cached_profiles()
        previous = self.previous(cached)
        try:
            body, interval = self.retrieve(self.url, self.headers)
            received, profiles = parse(body)
        except (FetchError, ValueError, RecursionError) as error:
            reason = (
                str(error)
                if isinstance(error, FetchError)
                else "неподдерживаемый или повреждённый ответ"
            )
            LOG.warning("Подписка не обновлена: %s", reason)
            if previous:
                LOG.info("Сохраняется подготовленная конфигурация")
            elif cached:
                profile = select(cached, None, self.allowed)
                if profile:
                    LOG.info("Восстановление из кешированной подписки")
                    self.make_desired(profile)
            return None
        original, current = inventory(cached), inventory(profiles)
        LOG.info(
            "Подписка получена: профилей %d, совместимых %d, добавлено %d, удалено %d",
            received,
            len(profiles),
            len(current - original),
            len(original - current),
        )
        selected = select(profiles, previous, self.allowed)
        publish(self.cache, profiles)
        publish(
            self.servers,
            [
                {
                    "name": p["name"],
                    "sha256": p["sha256"],
                    "transport": p["outbound"]["streamSettings"]["network"],
                }
                for p in profiles
            ],
        )
        if selected is not None:
            previous = self.make_desired(selected)
        else:
            LOG.warning(
                "Фильтр не нашёл профилей; существующая конфигурация не заменена"
            )
        publish(self.state, {"selected": previous, "updated_at": int(time.time())})
        return interval


def main():
    logging.basicConfig(
        level=os.environ.get("VPN_LOG_LEVEL", "INFO"),
        format="%(levelname)s %(message)s",
    )
    try:
        override = os.environ.get("VPN_SUBSCRIPTION_UPDATE_INTERVAL", "")
        interval = int(override or "3600")
        if not 300 <= interval <= 86400:
            raise ValueError("invalid interval")
        manager = Manager(source(), headers(), os.environ.get("VPN_PROFILE_FILTER", ""))
    except (OSError, ValueError, re.error):
        LOG.error(
            "Ошибка настроек подписки: проверьте URL/файл, заголовки, фильтр и интервал"
        )
        return 1
    while True:
        try:
            recommended = manager.update()
        except OSError:
            LOG.error(
                "Не удалось прочитать или записать файлы подписки; проверьте права и место на диске"
            )
            recommended = None
        wait = interval if override else (recommended or interval)
        time.sleep(wait)


if __name__ == "__main__":
    raise SystemExit(main())
