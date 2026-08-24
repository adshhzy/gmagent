"""Deprecated import namespace for V6-era integrations.

The active implementation lives in :mod:`gmagent.intent_v65`.  This package
contains no decision implementation; extending its search path keeps stored
imports readable during the V6.5 transition without mixing V6.4 source into
the production package.
"""

from importlib import import_module
from pathlib import Path

_active = import_module("gmagent.intent_v65")
__path__ = [str(Path(__file__).resolve().parent), *list(_active.__path__)]
