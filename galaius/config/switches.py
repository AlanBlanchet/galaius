"""A setting every galaius process of this computer reads the same (`switched`)."""

from galaius.config.settings import Config
from galaius.config.user import UserConfig


def switched(name: str) -> bool:
    """`Config`'s field `name` as the config file says it now, else as this process holds it: one started before a switch has the
    old value in its environment, and two processes that disagree would each undo what the other started."""
    said = UserConfig.get(name)
    return getattr(Config(**({} if said is None else {name: said})), name)
