"""Write the config file of the user for a test that refreshes a stored index.

A refresh reads each option that decides what an index holds from the
config files alone. So a test that gives such an option to ``Settings``
writes it to the user file as well.
"""

import json

from ish.settings import Settings, index_scope_names, user_config_path


def of_the_user(settings: Settings) -> Settings:
    """Write each option of *settings* that decides an index, and return *settings*.

    Leave out an option at its default. JSON writes a text, a number, a
    list, and a truth value as TOML does.
    """
    default = Settings()
    lines = [
        f"{name} = {json.dumps(getattr(settings, name), ensure_ascii=False)}\n"
        for name in index_scope_names()
        if getattr(settings, name) != getattr(default, name)
    ]
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")
    return settings
