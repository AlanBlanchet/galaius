"""A setting every galaius process of this computer reads the same (`setting`), and where a native program is used (`native_here`)."""

from pathlib import Path
from typing import Any

from galaius.config.settings import Config
from galaius.config.user import UserConfig


def setting(name: str) -> Any:
    """`Config`'s field `name` as the config file says it now, else as this process holds it: one started before a switch has the
    old value in its environment, and two processes that disagree would each undo what the other started."""
    said = UserConfig.get(name)
    return getattr(Config(**({} if said is None else {name: said})), name)


def switched(name: str) -> bool:
    """Whether the switch `name` is on for the whole computer (`setting`)."""
    return bool(setting(name))


def native_somewhere(name: str) -> bool:
    """Whether the native program the switch `name` is about is used anywhere on this computer."""
    return switched(name) or bool(_places())


def native_here(name: str, *, cwd: str | Path | None, run_id: str | None) -> bool:
    """Whether it is used for run `run_id`, or for the client that starts, in the folder `cwd`: everywhere where the switch is on, else
    where `Config.native_for` names that run or a folder holding `cwd`."""
    if switched(name):
        return True
    here = Path(cwd).resolve() if cwd else None
    return any((here is not None and here.is_relative_to(Path(place).expanduser().resolve())) if "/" in place or place.startswith("~")
               else bool(run_id) and run_id == place for place in _places())


def _places() -> list[str]:
    return [place for said in setting("native_for").split(",") if (place := said.strip())]
