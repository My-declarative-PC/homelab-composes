"""Deterministic selection independent of the provider's profile order."""

import re
from collections import Counter


def profile_filter(pattern):
    if not pattern:
        return lambda name: True
    if pattern.startswith("re:"):
        expression = re.compile(pattern[3:])
        return lambda name: expression.search(name) is not None
    return lambda name: name == pattern


def endpoint(profile):
    settings = profile["outbound"]["settings"]
    return settings["address"], settings["port"]


def inventory(profiles):
    names = Counter(profile["name"] for profile in profiles)
    return {
        (profile["name"],)
        if profile["name"] and names[profile["name"]] == 1
        else (
            profile["name"],
            *endpoint(profile),
            profile["outbound"]["streamSettings"]["network"],
        )
        for profile in profiles
    }


def select(profiles, previous, allowed):
    compatible = sorted(
        (p for p in profiles if allowed(p["name"])),
        key=lambda p: (p["name"].casefold(), endpoint(p), p["sha256"]),
    )
    if not compatible:
        return None
    if previous:
        for profile in compatible:
            if previous["sha256"] == profile["sha256"]:
                return profile
        matches = [
            profile for profile in compatible if profile["name"] == previous["name"]
        ]
        if len(matches) == 1 and previous["name"]:
            return matches[0]
        previous_endpoint = previous["endpoint"]
        for profile in matches:
            if list(endpoint(profile)) == previous_endpoint:
                return profile
    return compatible[0]
