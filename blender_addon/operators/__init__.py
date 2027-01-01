from .main import CLASSES as _MAIN_CLASSES
from .workspace import CLASSES as _WORKSPACE_CLASSES

CLASSES = tuple(_MAIN_CLASSES) + tuple(_WORKSPACE_CLASSES)

__all__ = ["CLASSES"]
